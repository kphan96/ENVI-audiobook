"""Upcoming audio should be generated ahead of playback, without duplicate work."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import main
from app.progress import ProgressStore
from app.tts import _TtsGate


class TtsGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_playback_request_runs_before_waiting_prefetch(self):
        gate = _TtsGate(1)
        order: list[str] = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def holder():
            await gate.acquire(False)
            started.set()
            await release.wait()
            order.append("holder")
            await gate.release()

        async def prefetch():
            await started.wait()
            await gate.acquire(False)
            order.append("prefetch")
            await gate.release()

        async def playback():
            await started.wait()
            await asyncio.sleep(0)
            await gate.acquire(True)
            order.append("playback")
            await gate.release()

        hold_task = asyncio.create_task(holder())
        await started.wait()
        prefetch_task = asyncio.create_task(prefetch())
        playback_task = asyncio.create_task(playback())
        await asyncio.sleep(0.02)
        release.set()
        await asyncio.gather(hold_task, prefetch_task, playback_task)
        self.assertEqual(order, ["holder", "playback", "prefetch"])


class AudioPrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ProgressStore(self.root / "library.db")
        self.audio = self.root / "audio"
        self.audio.mkdir()
        self.book_id = "prefetch-book"
        self.store.create_pending_book(
            book_id=self.book_id,
            title="Prefetch",
            source_name="prefetch.txt",
            language="vi",
            voice="vi-VN-HoaiMyNeural",
            speed=1.0,
        )
        chunks = [
            {"index": i, "text": f"Đoạn văn số {i} dùng để kiểm tra.", "page": 1}
            for i in range(4)
        ]
        self.store.finalize_book(
            book_id=self.book_id,
            language="vi",
            voice="vi-VN-HoaiMyNeural",
            speed=1.0,
            chunks=chunks,
            page_count=1,
            pages=[{"page": 1, "text": "Đoạn văn kiểm tra."}],
        )
        self.calls: list[int] = []
        self.active = 0
        self.max_active = 0

        async def fake_synth(text, out_path, *, voice, speed=1.0, foreground=True):
            index = int(Path(out_path).name.split("_")[1])
            self.calls.append(index)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            await asyncio.sleep(0.05)
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_bytes(b"ID3fake-mp3")
            self.active -= 1
            return Path(out_path), "vi"

        self.synth_patch = patch.object(main, "synthesize_to_file", fake_synth)
        self.store_patch = patch.object(main, "store", self.store)
        self.audio_patch = patch.object(main, "AUDIO", self.audio)
        self.synth_patch.start()
        self.store_patch.start()
        self.audio_patch.start()
        main._audio_jobs.clear()
        main._lookahead_targets.clear()
        main._lookahead_runners.clear()

    async def asyncTearDown(self):
        runner = main._lookahead_runners.get(self.book_id)
        if runner:
            runner.cancel()
        self.synth_patch.stop()
        self.store_patch.stop()
        self.audio_patch.stop()
        self.tmp.cleanup()

    async def test_shared_job_synthesizes_a_chunk_once(self):
        first = asyncio.create_task(
            main.ensure_chunk_audio(
                self.book_id, 0, "vi-VN-HoaiMyNeural", 1.0, foreground=True
            )
        )
        second = asyncio.create_task(
            main.ensure_chunk_audio(
                self.book_id, 0, "vi-VN-HoaiMyNeural", 1.0, foreground=False
            )
        )
        path_a, _lang = await first
        path_b, _lang = await second
        self.assertEqual(path_a, path_b)
        self.assertEqual(self.calls, [0])
        self.assertTrue(path_a.exists())

    async def test_lookahead_generates_upcoming_chunks(self):
        main.schedule_lookahead(self.book_id, 0, "vi-VN-HoaiMyNeural", 1.0, count=4)
        runner = main._lookahead_runners[self.book_id]
        await asyncio.wait_for(runner, timeout=2)
        for index in range(4):
            path = main._audio_path(self.book_id, index, "vi-VN-HoaiMyNeural", 1.0)
            self.assertTrue(path.exists(), f"missing chunk {index}")
        self.assertEqual(sorted(self.calls), [0, 1, 2, 3])
        self.assertGreaterEqual(self.max_active, 2)


if __name__ == "__main__":
    unittest.main()
