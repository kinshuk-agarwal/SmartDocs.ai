import { describe, expect, it } from "vitest";

import { mergeFiles, validateSelection } from "./validation";

const limits = { max_upload_bytes: 10, max_files_per_request: 2, supported_extensions: [".pdf", ".txt"] };
const file = (name: string, size: number, lastModified = 1) => new File(["x".repeat(size)], name, { lastModified });

describe("validateSelection", () => {
  it("mirrors the server's request-level checks", () => {
    const files = [file("ok.txt", 5), file("bad.exe", 5), file("empty.txt", 0), file("big.pdf", 11), file("noext", 3)];
    const { issues, tooMany } = validateSelection(files, limits);
    expect(issues.map((i) => i.file.name)).toEqual(["bad.exe", "empty.txt", "big.pdf", "noext"]);
    expect(issues[0].message).toContain("Unsupported type (.exe)");
    expect(issues[2].message).toContain("limit");
    expect(tooMany).toBe(true);
  });

  it("accepts upper-case extensions like the server", () => {
    expect(validateSelection([file("REPORT.PDF", 3)], limits).issues).toEqual([]);
  });
});

describe("mergeFiles", () => {
  it("skips exact repeats but keeps same-named different files", () => {
    const a = file("a.txt", 3, 1);
    const merged = mergeFiles([a], [file("a.txt", 3, 1), file("a.txt", 4, 2)]);
    expect(merged).toHaveLength(2);
  });
});
