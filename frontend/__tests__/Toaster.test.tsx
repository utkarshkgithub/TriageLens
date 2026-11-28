import { act, render, screen, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { toast } from "sonner";
import { Toaster } from "@/components/ui/sonner";

it("shows action feedback and follows the workspace theme", async () => {
  document.documentElement.classList.add("dark");
  const { container } = render(<Toaster />);
  act(() => {
    toast.success("Settings saved", { id: "toast-test" });
  });
  expect(await screen.findByText("Settings saved")).toBeInTheDocument();
  expect(container.querySelector("[data-sonner-toaster]")).toHaveAttribute(
    "data-sonner-theme",
    "dark",
  );
  act(() => {
    document.documentElement.classList.remove("dark");
  });
  await waitFor(() =>
    expect(container.querySelector("[data-sonner-toaster]")).toHaveAttribute(
      "data-sonner-theme",
      "light",
    ),
  );
  act(() => {
    toast.dismiss("toast-test");
  });
});
