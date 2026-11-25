import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/overlays";
import type { SourceDocument } from "@/lib/api/types";
import { AnswerBody, linkCitations } from "./AnswerBody";

const sources: SourceDocument[] = [
  { rank: 1, content: "a", distance: 0.1, metadata: { source: "guide.md", page: 3 } },
  { rank: 2, content: "b", distance: 0.2, metadata: { source: "policy.txt" } },
];

const renderAnswer = (answer: string, onCite = vi.fn()) =>
  render(<TooltipProvider><AnswerBody answer={answer} sources={sources} onCite={onCite} /></TooltipProvider>);

describe("linkCitations", () => {
  it("links only citations that match a returned source", () => {
    expect(linkCitations("Yes [1]. Also [1, 2]. Not [7]. Link [x](http://a).", 2))
      .toBe("Yes [1](#cite-1). Also [1](#cite-1)[2](#cite-2). Not [7]. Link [x](http://a).");
  });
});

describe("AnswerBody", () => {
  it("renders citation chips that jump to the matching source", async () => {
    const onCite = vi.fn();
    renderAnswer("Vendors must register [1] and pass review [2].", onCite);
    await userEvent.click(screen.getByRole("button", { name: /Citation 2: policy\.txt/ }));
    expect(onCite).toHaveBeenCalledWith(2);
    expect(screen.getByRole("button", { name: /Citation 1: guide\.md · p\. 3/ })).toBeInTheDocument();
  });

  it("never injects HTML from the model answer", () => {
    const { container } = renderAnswer('<img src=x onerror="alert(1)"><script>alert(2)</script><b>bold</b> text [1]');
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain("text");
  });

  it("drops markdown images and renders links inert", () => {
    const { container } = renderAnswer("![x](http://evil/x.png) see [here](javascript:alert(1)) and [site](https://example.com)");
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(screen.getByText("here")).toBeInTheDocument();
  });
});
