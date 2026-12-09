import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SaveErrorNotice, SaveIndicator } from "./SaveIndicator";

const STORAGE =
  "This demo has reached its storage limit. Delete a resume or some saved versions to keep editing.";

describe("SaveIndicator", () => {
  it("keeps the top bar text short for a refused save and leaves the announcing to the notice", () => {
    const { container } = render(<SaveIndicator status="error" detail={STORAGE} />);
    expect(screen.getByText("Couldn't save")).toBeInTheDocument();
    expect(screen.queryByText(STORAGE)).not.toBeInTheDocument();
    expect(container.firstElementChild).toHaveAttribute("aria-live", "off");
  });

  it("says Couldn't save without a detail, and announces it", () => {
    const { container } = render(<SaveIndicator status="error" />);
    expect(screen.getByText("Couldn't save")).toBeInTheDocument();
    expect(container.firstElementChild).toHaveAttribute("aria-live", "polite");
  });

  it("shows the other statuses unchanged", () => {
    render(<SaveIndicator status="saved" detail={STORAGE} />);
    expect(screen.getByText("Saved")).toBeInTheDocument();
    expect(screen.queryByText(STORAGE)).not.toBeInTheDocument();
  });
});

describe("SaveErrorNotice", () => {
  it("shows the full reason as a visible alert, untruncated", () => {
    render(<SaveErrorNotice status="error" detail={STORAGE} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(STORAGE);
    expect(alert).not.toHaveClass("truncate");
  });

  it("clears once a save succeeds, and shows nothing without a detail", () => {
    const { rerender } = render(<SaveErrorNotice status="error" detail={STORAGE} />);
    rerender(<SaveErrorNotice status="saved" detail={null} />);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    rerender(<SaveErrorNotice status="error" />);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
