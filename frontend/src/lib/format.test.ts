import { describe, expect, it } from "vitest";

import { formatBytes, formatDuration, formatRelative, formatUtc, locationLabel, modelLabel, parseUtc, pluralize } from "./format";

describe("UTC timestamps", () => {
  it("parses API timestamps ending in Z as UTC", () => {
    expect(parseUtc("2026-11-20T12:48:11.710093Z").toISOString()).toBe("2026-11-20T12:48:11.710Z");
  });

  it("treats a timestamp without an offset as UTC, never local time", () => {
    expect(parseUtc("2026-01-01T12:00:00").toISOString()).toBe("2026-01-01T12:00:00.000Z");
  });

  it("respects explicit offsets", () => {
    expect(parseUtc("2026-01-01T17:30:00+05:30").toISOString()).toBe("2026-01-01T12:00:00.000Z");
  });

  it("formats the exact UTC value for tooltips", () => {
    expect(formatUtc("2026-11-20T12:48:11.710093Z")).toBe("2026-11-20 12:48:11 UTC");
  });

  it("formats relative times against a fixed clock", () => {
    const now = new Date("2026-11-20T12:00:00Z");
    expect(formatRelative("2026-11-20T11:59:50Z", now)).toBe("just now");
    expect(formatRelative("2026-11-20T11:55:00Z", now)).toBe("5 min ago");
    expect(formatRelative("2026-11-20T09:00:00Z", now)).toBe("3 h ago");
    expect(formatRelative("2026-11-18T12:00:00Z", now)).toBe("2 d ago");
  });
});

describe("number formatting", () => {
  it("formats bytes, durations and plurals", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(25 * 1024 * 1024)).toBe("25 MB");
    expect(formatDuration(570)).toBe("570 ms");
    expect(formatDuration(1700)).toBe("1.7 s");
    expect(pluralize(1, "chunk")).toBe("1 chunk");
    expect(pluralize(3, "chunk")).toBe("3 chunks");
  });

  it("labels locations and models", () => {
    expect(locationLabel({ page: 3 })).toBe("p. 3");
    expect(locationLabel({ row: 2 })).toBe("row 2");
    expect(locationLabel({})).toBe("");
    expect(modelLabel("sentence-transformers/all-MiniLM-L6-v2")).toBe("all-MiniLM-L6-v2");
  });
});
