import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ScoreMeter } from "./ScoreMeter";

describe("ScoreMeter", () => {
  it("labels the band with text (never color alone)", () => {
    render(<ScoreMeter score={82} />);
    expect(screen.getByText("Strong")).toBeInTheDocument();
    expect(screen.getByText("82")).toBeInTheDocument();
  });

  it("uses the right band per range", () => {
    const { rerender } = render(<ScoreMeter score={60} />);
    expect(screen.getByText("Good")).toBeInTheDocument();
    rerender(<ScoreMeter score={30} />);
    expect(screen.getByText("Needs work")).toBeInTheDocument();
  });

  it("exposes an accessible progressbar with the score", () => {
    render(<ScoreMeter score={75} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "75");
  });

  it("keeps the ATS caption by default", () => {
    render(<ScoreMeter score={60} />);
    expect(screen.getByText(/ATS fit: under 50 needs work/)).toBeInTheDocument();
  });

  it("takes a caption in place of the ATS one", () => {
    render(<ScoreMeter score={60} caption="Match with the posting: under 50 needs work · 50 to 74 good · 75+ strong." />);
    expect(screen.getByText("Match with the posting: under 50 needs work · 50 to 74 good · 75+ strong.")).toBeInTheDocument();
    expect(screen.queryByText(/ATS fit/)).not.toBeInTheDocument();
  });

  it("names the bar by what it measures", () => {
    const { rerender } = render(<ScoreMeter score={60} />);
    expect(screen.getByRole("progressbar")).toHaveAccessibleName("ATS match score 60 of 100: Good");
    rerender(<ScoreMeter score={60} label="Match with the posting" />);
    expect(screen.getByRole("progressbar")).toHaveAccessibleName("Match with the posting 60 of 100: Good");
  });

  it("fills the bar with a transform, not its width", () => {
    render(<ScoreMeter score={82} />);
    const fill = screen.getByRole("progressbar").firstElementChild as HTMLElement;
    expect(fill.style.transform).toBe("scaleX(0.82)");
    expect(fill.style.width).toBe("");
    // The track rounds and clips both ends; a rounded fill would squash its end when scaled down.
    expect(fill).not.toHaveClass("rounded-full");
    expect(screen.getByRole("progressbar")).toHaveClass("overflow-hidden", "rounded-full");
  });
});
