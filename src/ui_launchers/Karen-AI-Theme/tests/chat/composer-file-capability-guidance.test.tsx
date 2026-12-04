import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { KarenComposerFileExplorer } from "@/components/chat/KarenComposerFileExplorer";

vi.mock("@/components/plugins/FileExplorerInventoryHost", () => ({
  FileExplorerInventoryHost: () => <div data-testid="inventory-host" />,
}));
vi.mock("@/components/plugins/PluginHost", () => ({
  PluginHost: () => <div />,
}));

afterEach(cleanup);

describe("composer file reference capability guidance", () => {
  it("distinguishes attested submission support from a legacy reference-only conversation", () => {
    const onAttach = vi.fn();
    const view = render(<KarenComposerFileExplorer pluginId="file-explorer" onAttach={onAttach} />);
    expect(screen.queryByTestId("inventory-host")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Browse files" }));
    expect(screen.getByText(/Sending attached files is not supported in this conversation/)).toBeTruthy();
    expect(screen.queryByText(/Karen checks access, revision and supported content/)).toBeNull();
    view.rerender(<KarenComposerFileExplorer pluginId="file-explorer" onAttach={onAttach} attachmentSubmissionSupported />);
    expect(screen.getByText(/Karen checks access, revision and supported content/)).toBeTruthy();
    expect(screen.queryByText(/Sending attached files is not supported in this conversation/)).toBeNull();
    view.rerender(<KarenComposerFileExplorer pluginId="file-explorer" onAttach={onAttach} attachmentSubmissionSupported={false} />);
    expect(screen.getByText(/Sending attached files is not supported in this conversation/)).toBeTruthy();
    expect(onAttach).not.toHaveBeenCalled();
  });
});
