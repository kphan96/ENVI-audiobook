/**
 * Align the spoken TTS chunk with the paragraphs shown on the page.
 * Matching is sequential so repeated wording later on the page cannot steal
 * the highlight, and a chunk that spans several short paragraphs lights all of them.
 */
(function (global) {
  function tokens(text) {
    return String(text || "")
      .toLowerCase()
      .normalize("NFKC")
      .replace(/[^\p{L}\p{N}]+/gu, " ")
      .trim()
      .split(/\s+/)
      .filter(Boolean);
  }

  function splitLongUnit(line) {
    // Bilingual extracts sometimes store a whole page as one line. Split those
    // into sentences so the highlight can follow the spoken paragraph.
    if (line.length < 240) return [line];
    const parts = line
      .split(/(?<=[.?!…])\s+/u)
      .map((part) => part.trim())
      .filter(Boolean);
    return parts.length ? parts : [line];
  }

  function splitDisplayUnits(pageText) {
    const units = [];
    for (const block of String(pageText || "").split(/\n+/)) {
      const line = block.trim();
      if (!line) continue;
      if (line.includes(" | ")) {
        for (const part of line.split(/\s*\|\s*/)) {
          const p = part.trim();
          if (p) units.push(...splitLongUnit(p));
        }
      } else {
        units.push(...splitLongUnit(line));
      }
    }
    return units;
  }

  function equalAt(hay, hayPos, needle) {
    if (hayPos < 0 || hayPos + needle.length > hay.length) return false;
    for (let i = 0; i < needle.length; i += 1) {
      if (hay[hayPos + i] !== needle[i]) return false;
    }
    return true;
  }

  function indexOfSlice(hay, needle, from) {
    if (!needle.length) return -1;
    for (let i = from; i <= hay.length - needle.length; i += 1) {
      if (equalAt(hay, i, needle)) return i;
    }
    return -1;
  }

  function matchUnit(unitWords, chunkWords, chunkPos) {
    const remaining = chunkWords.length - chunkPos;
    if (remaining <= 0 || !unitWords.length) return null;

    // The next spoken span is exactly this paragraph / line.
    if (unitWords.length <= remaining && equalAt(chunkWords, chunkPos, unitWords)) {
      return { nextPos: chunkPos + unitWords.length, matched: unitWords.length };
    }

    // This chunk ends inside the paragraph, starting at its first word.
    if (
      remaining < unitWords.length &&
      equalAt(unitWords, 0, chunkWords.slice(chunkPos))
    ) {
      return { nextPos: chunkWords.length, matched: remaining };
    }

    // Chunk starts or continues mid-paragraph (TTS split inside a long line).
    // Try a shorter needle when the chunk continues past the end of this unit.
    const maxNeedle = Math.min(remaining, unitWords.length, 8);
    const minNeedle =
      remaining === 1 || unitWords.length === 1 ? 1 : Math.min(3, maxNeedle);
    // Speech cleanup sometimes drops the first half of a number ("14.000" -> "000").
    // A two-word match is enough when it finishes this display unit.
    const floorNeedle = Math.min(minNeedle, 2);
    for (let needleLen = maxNeedle; needleLen >= floorNeedle; needleLen -= 1) {
      const needle = chunkWords.slice(chunkPos, chunkPos + needleLen);
      const idx = indexOfSlice(unitWords, needle, 0);
      if (idx < 0) continue;
      let i = idx;
      let p = chunkPos;
      while (
        i < unitWords.length &&
        p < chunkWords.length &&
        unitWords[i] === chunkWords[p]
      ) {
        i += 1;
        p += 1;
      }
      const matched = p - chunkPos;
      const finishesUnit = i === unitWords.length && matched >= 2;
      if (matched >= minNeedle || finishesUnit) {
        return { nextPos: p, matched };
      }
    }

    // Small cleanup drift between display text and spoken chunk text.
    const window = chunkWords.slice(chunkPos, chunkPos + unitWords.length + 6);
    let wi = 0;
    let hits = 0;
    let lastHit = -1;
    for (const word of unitWords) {
      let found = -1;
      for (let j = wi; j < window.length; j += 1) {
        if (window[j] === word) {
          found = j;
          break;
        }
      }
      if (found >= 0) {
        hits += 1;
        wi = found + 1;
        lastHit = found;
      }
    }
    const unitCover = hits / unitWords.length;
    const chunkCover = hits / Math.min(remaining, unitWords.length);
    if (hits >= 3 && unitCover >= 0.72 && chunkCover >= 0.55 && lastHit >= 0) {
      return {
        nextPos: Math.min(chunkWords.length, chunkPos + lastHit + 1),
        matched: hits,
      };
    }
    return null;
  }

  function unitFinished(unitWords, chunkWords, chunkPosAfter) {
    if (chunkPosAfter < chunkWords.length) return true;
    if (!unitWords.length) return true;
    return chunkWords[chunkPosAfter - 1] === unitWords[unitWords.length - 1];
  }

  function alignChunk(unitTokens, chunkWords, unitCursor) {
    const highlighted = [];
    let chunkPos = 0;
    let started = false;
    let nextCursor = unitCursor;

    for (let i = unitCursor; i < unitTokens.length; i += 1) {
      if (chunkPos >= chunkWords.length) break;
      const matched = matchUnit(unitTokens[i], chunkWords, chunkPos);
      if (matched) {
        highlighted.push(i);
        chunkPos = matched.nextPos;
        started = true;
        nextCursor = unitFinished(unitTokens[i], chunkWords, chunkPos) ? i + 1 : i;
        continue;
      }
      // Captions, table rows, and other unspoken lines can sit between paragraphs.
      if (!started) continue;
    }

    return { highlighted, nextCursor, started };
  }

  function chunkText(chunk) {
    return (chunk && (chunk.text || chunk.preview)) || "";
  }

  function alignChunkText(unitTokens, text, unitCursor) {
    const words = tokens(text);
    const primary = alignChunk(unitTokens, words, unitCursor);
    if (primary.started) return primary;
    // Speech text can keep a short prefix the displayed page dropped,
    // such as a stray "Â" or a date fragment like "200 TCN".
    for (let drop = 1; drop <= 3 && words.length - drop >= 4; drop += 1) {
      const retry = alignChunk(unitTokens, words.slice(drop), unitCursor);
      if (retry.started) return retry;
    }
    return primary;
  }

  function unitsForChunk(units, text) {
    return alignChunkText(units.map(tokens), text, 0).highlighted;
  }

  function unitsForActiveChunk(units, chunks, activeChunkIndex) {
    if (activeChunkIndex == null || !units.length) return [];
    const ordered = [...(chunks || [])].sort((a, b) => a.index - b.index);
    const unitTokens = units.map(tokens);
    let unitCursor = 0;

    for (const chunk of ordered) {
      const aligned = alignChunkText(unitTokens, chunkText(chunk), unitCursor);
      if (chunk.index === activeChunkIndex) {
        if (aligned.highlighted.length) return aligned.highlighted;
        break;
      }
      if (aligned.started) unitCursor = aligned.nextCursor;
    }

    const active = ordered.find((chunk) => chunk.index === activeChunkIndex);
    const text = chunkText(active);
    return text ? unitsForChunk(units, text) : [];
  }

  const api = {
    tokens,
    splitDisplayUnits,
    unitsForChunk,
    unitsForActiveChunk,
  };

  global.EnviHighlight = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
