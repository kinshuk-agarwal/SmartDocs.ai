import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { Providers } from "@/App";
import { createQueryClient } from "@/lib/hooks";
import { mockApi, SHELL } from "@/test/utils";
import { UploadDialog, UploadResults } from "./UploadDialog";

function renderDialog() {
  return render(
    <Providers client={createQueryClient()}>
      <MemoryRouter><UploadDialog open onOpenChange={() => {}} /></MemoryRouter>
    </Providers>,
  );
}

describe("UploadDialog", () => {
  it("blocks files the server would reject, before anything is sent", async () => {
    const calls = mockApi(SHELL);
    renderDialog();
    const input = await screen.findByTestId("upload-input");
    await screen.findByText(/up to 1.0 KB each/);
    await userEvent.upload(input, [
      new File(["hello"], "ok.txt"),
      new File(["MZ"], "tool.exe"),
      new File(["x".repeat(2048)], "huge.pdf"),
    ], { applyAccept: false });
    const list = screen.getByRole("list", { name: "Selected files" });
    expect(within(list).getByText(/Unsupported type \(.exe\)/)).toBeInTheDocument();
    expect(within(list).getByText(/Larger than the 1.0 KB limit/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Upload and index/ })).toBeDisabled();
    expect(calls.some((c) => c.url.pathname.endsWith("/add_docs"))).toBe(false);

    await userEvent.click(screen.getByRole("button", { name: "Remove tool.exe" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove huge.pdf" }));
    expect(screen.getByRole("button", { name: /Upload and index/ })).toBeEnabled();
  });
});

describe("UploadResults", () => {
  it("shows per-file outcomes for a partially failed upload", () => {
    render(
      <Providers client={createQueryClient()}>
        <MemoryRouter>
          <UploadResults
            jobId="job12345678"
            jobStatus="partially_failed"
            items={[
              { filename: "a.txt", outcome: "created", status: "succeeded", document_id: "d1", document_version_id: "v1", version_number: 1, error: null, error_code: null },
              { filename: "a-copy.txt", outcome: "duplicate", status: "duplicate", document_id: "d1", document_version_id: "v1", version_number: 1, error: null, error_code: null },
              { filename: "scan.pdf", outcome: "created", status: "failed", document_id: "d2", document_version_id: "v2", version_number: 1, error: "Could not read scan.pdf: the file appears to be corrupt", error_code: "parse_failed" },
            ]}
          />
        </MemoryRouter>
      </Providers>,
    );
    expect(screen.getByText("Partially failed")).toBeInTheDocument();
    expect(screen.getByText("1 indexed · 1 duplicate · 1 failed")).toBeInTheDocument();
    expect(screen.getByText(/the file appears to be corrupt/)).toBeInTheDocument();
    expect(screen.getByText("parse_failed")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Job job12345/ })).toHaveAttribute("href", "/pipeline/jobs/job12345678");
  });
});
