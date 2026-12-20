import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const highlight = require("../static/highlight.js");

function unitsOf(pageText) {
  return highlight.splitDisplayUnits(pageText);
}

test("packed short paragraphs all highlight while that chunk is spoken", () => {
  const page = [
    "The morning train left the station before sunrise.",
    "Marta checked her ticket twice and sat by the window.",
    "Outside, the fields were still silver with frost.",
    "A child across the aisle hummed a song about the sea.",
    "When the conductor came through, Marta smiled and handed him the ticket.",
    "The train curved along the river and the city finally appeared.",
    "She stepped onto the platform and looked for the blue umbrella.",
    "Her brother was waiting there, holding two cups of coffee.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    {
      index: 0,
      text: "The morning train left the station before sunrise. Marta checked her ticket twice and sat by the window. Outside, the fields were still silver with frost. A child across the aisle hummed a song about the sea. When the conductor came through, Marta smiled and handed him the ticket.",
    },
    {
      index: 1,
      text: "The train curved along the river and the city finally appeared. She stepped onto the platform and looked for the blue umbrella. Her brother was waiting there, holding two cups of coffee.",
    },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0, 1, 2, 3, 4]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [5, 6, 7]);
});

test("similar paragraphs highlight only the ones in the current chunk", () => {
  const page = [
    "Lesson 1. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly.",
    "Lesson 2. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly.",
    "Lesson 3. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly.",
    "Lesson 4. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    {
      index: 0,
      text: "Lesson 1. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly. Lesson 2. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly.",
    },
    {
      index: 1,
      text: "Lesson 3. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly. Lesson 4. This paragraph explains how to place objects in the scene and how lighting should stay soft while the camera moves slowly.",
    },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0, 1]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [2, 3]);
});

test("unspoken captions and table labels stay unhighlighted", () => {
  const page = [
    "Introduction to the garden.",
    "The gardener watered the roses every evening after work.",
    "Figure 1. Roses beside the wooden fence",
    "The roses grew taller than the fence by midsummer.",
    "Table 1. Watering schedule",
    "Monday Wednesday Friday",
    "2 liters 2 liters 3 liters",
    "By August the garden needed less water because the rains returned.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    {
      index: 0,
      text: "Introduction to the garden. The gardener watered the roses every evening after work. The roses grew taller than the fence by midsummer. 2 liters 2 liters 3 liters. By August the garden needed less water because the rains returned.",
    },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0, 1, 3, 6, 7]);
});

test("repeated market wording does not jump ahead of the spoken chunk", () => {
  const page = [
    "The market opens at dawn beside the old stone bridge.",
    "Farmers bring apples, pears, and warm bread to the market.",
    "The market stays busy until noon beside the old stone bridge.",
    "Shoppers buy apples, pears, and warm bread at the market.",
    "The market closes at dusk beside the old stone bridge.",
    "Vendors pack apples, pears, and warm bread from the market.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    {
      index: 0,
      text: "The market opens at dawn beside the old stone bridge. Farmers bring apples, pears, and warm bread to the market. The market stays busy until noon beside the old stone bridge. Shoppers buy apples, pears, and warm bread at the market. The market closes at dusk beside the old stone bridge.",
    },
    {
      index: 1,
      text: "Vendors pack apples, pears, and warm bread from the market.",
    },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0, 1, 2, 3, 4]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [5]);
});

test("a chunk that starts mid-paragraph still highlights that paragraph", () => {
  const page = [
    "The old map showed a river, a mill, and a road that climbed into the hills before it disappeared.",
    "Travelers used the mill as a landmark when the fog came down.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    {
      index: 0,
      text: "The old map showed a river, a mill, and a road that climbed",
    },
    {
      index: 1,
      text: "into the hills before it disappeared. Travelers used the mill as a landmark when the fog came down.",
    },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [0, 1]);
});

test("Vietnamese paragraphs stay aligned with the spoken chunk", () => {
  const page = [
    "Buổi sáng, Lan mở cửa sổ và nghe tiếng chim ngoài vườn.",
    "Cô pha một ấm trà rồi ngồi đọc sách bên bàn gỗ.",
    "Ngoài đường, trẻ em đang chạy theo một quả bóng đỏ.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    {
      index: 0,
      text: "Buổi sáng, Lan mở cửa sổ và nghe tiếng chim ngoài vườn. Cô pha một ấm trà rồi ngồi đọc sách bên bàn gỗ.",
    },
    {
      index: 1,
      text: "Ngoài đường, trẻ em đang chạy theo một quả bóng đỏ.",
    },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0, 1]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [2]);
});

test("a spoken chunk still highlights when speech kept a dropped prefix", () => {
  const page = [
    "14.000 feet.",
    "11.600 TCN — The polar axis shifted and the last ice age ended.",
    "Tàn dư cuối cùng của nền văn minh kim tự tháp thuộc Đế chế cũ.",
  ].join("\n\n");
  const units = unitsOf(page);
  const chunks = [
    { index: 0, text: "000 feet. 11. 600 TCN — The polar axis shifted and the last ice age ended." },
    { index: 1, text: "200 TCN Tàn dư cuối cùng của nền văn minh kim tự tháp thuộc Đế chế cũ." },
  ];

  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0, 1]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [2]);
});

test("bilingual table cells highlight the spoken language column", () => {
  const page = "The cat sat on the mat. | Con mèo ngồi trên tấm thảm.\nThe dog ran home. | Con chó chạy về nhà.";
  const units = unitsOf(page);
  const chunks = [
    { index: 0, text: "The cat sat on the mat." },
    { index: 1, text: "The dog ran home." },
  ];

  assert.deepEqual(units, [
    "The cat sat on the mat.",
    "Con mèo ngồi trên tấm thảm.",
    "The dog ran home.",
    "Con chó chạy về nhà.",
  ]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 0), [0]);
  assert.deepEqual(highlight.unitsForActiveChunk(units, chunks, 1), [2]);
});
