import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { FileControl } from "./FileControl";

describe("FileControl", () => {
  it("names the input, shows the placeholder, and reports the chosen file", () => {
    const onFile = vi.fn();
    render(<FileControl ariaLabel="Upload a file" onFile={onFile} />);
    const input = screen.getByLabelText("Upload a file");
    expect(input).toHaveAttribute("type", "file");
    expect(input.closest("label")).toHaveClass("relative");
    expect(screen.getByText("PDF or DOCX")).toBeInTheDocument();
    const file = new File(["x"], "posting.pdf", { type: "application/pdf" });
    fireEvent.change(input, { target: { files: [file] } });
    expect(onFile).toHaveBeenCalledWith(file);
  });

  it("shows the file name, and a reading state", () => {
    const { rerender } = render(<FileControl ariaLabel="Upload" onFile={() => {}} fileName="job.docx" />);
    expect(screen.getByText("job.docx")).toBeInTheDocument();
    rerender(<FileControl ariaLabel="Upload" onFile={() => {}} fileName="job.docx" reading />);
    expect(screen.getByText(/Reading file/)).toBeInTheDocument();
  });

  it("clears the input after each pick so the same file can be chosen again", () => {
    render(<FileControl ariaLabel="Upload" onFile={() => {}} />);
    const input = screen.getByLabelText("Upload") as HTMLInputElement;
    const file = new File(["x"], "posting.pdf", { type: "application/pdf" });
    const user = userEvent.setup();
    return user.upload(input, file).then(() => expect(input.value).toBe(""));
  });
});
