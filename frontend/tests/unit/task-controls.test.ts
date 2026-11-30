import { afterEach, expect, it, vi } from "vitest";
import { http } from "@/api/http";
import { cancelTask } from "@/api/tasks";

afterEach(() => vi.restoreAllMocks());

it("sends explicit cancellation for the selected execution generation", async () => {
  const selection = { generation: 3, run_id: "run-id" };
  const payload = { ...selection, task_id: "task-id", status: "cancelling" };
  const post = vi.spyOn(http, "post").mockResolvedValue({ data: payload });
  await expect(cancelTask("task-id", selection)).resolves.toEqual(payload);
  expect(post).toHaveBeenCalledOnce();
  expect(post).toHaveBeenCalledWith("/tasks/task-id/cancel", selection);
});
