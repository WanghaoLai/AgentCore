import type { WorkflowRef } from "@/types";

export function isResearchWorkflow(workflow?: WorkflowRef | null) {
  return workflow?.workflow_id === "enterprise-knowledge-research";
}

export function workflowLabel(workflow: WorkflowRef) {
  const name = isResearchWorkflow(workflow)
    ? "企业知识研究"
    : workflow.workflow_id;
  return `${name} · v${workflow.version}`;
}

const researchSteps: Record<string, string> = {
  "prepare-research": "整理研究需求",
  research: "检索与分析",
  "verify-evidence": "核验引用证据",
  "render-research-report": "生成研究报告",
};

export function workflowStepLabel(
  workflow: WorkflowRef | undefined,
  step: string,
) {
  return isResearchWorkflow(workflow) ? (researchSteps[step] ?? step) : step;
}

export const taskStatuses = {
  queued: "排队中",
  running: "运行中",
  cancelling: "停止中",
  needs_review: "待核对",
  succeeded: "已完成",
  failed: "执行失败",
  cancelled: "已取消",
  timed_out: "已超时",
  interrupted: "已中断",
} as const;

const reasons: Record<string, string> = {
  lease_expired: "Worker 租约已过期",
  worker_shutdown: "Worker 已退出",
  checkpoint_unavailable: "输入或 Checkpoint 校验失败",
  tool_effect_unknown: "工具效果待确认",
  cleanup_timeout: "执行资源清理超时",
  execution_failed: "执行失败",
  retryable_failure: "执行中断",
  queue_timeout: "排队超时",
  deadline_exceeded: "达到运行时限",
  user_cancelled: "用户请求取消",
};

export const taskReason = (reason: string | null) =>
  reason ? reasons[reason] || "请检查执行记录" : "";

export function taskTime(value: string | null) {
  return value
    ? new Intl.DateTimeFormat("zh-CN", {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(new Date(value))
    : "—";
}
