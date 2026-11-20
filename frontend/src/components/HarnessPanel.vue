<script setup lang="ts">
import type { HarnessBudget } from "@/types";
defineProps<{ budget?: HarnessBudget; warnings?: string[] }>();
</script>
<template>
  <aside
    v-if="budget || warnings?.length"
    class="harness-panel"
    aria-label="执行预算与治理"
  >
    <template v-if="budget">
      <strong>本次执行预算</strong>
      <div class="budget-values">
        <span
          >模型尝试 {{ budget.model_attempts }} /
          {{ budget.max_model_attempts }}</span
        >
        <span
          >工具调用 {{ budget.tool_calls }} / {{ budget.max_tool_calls }}</span
        >
        <span>报告 Token {{ budget.reported_tokens }}</span>
        <span
          >估算 Token {{ budget.estimated_tokens }} · 预留
          {{ budget.reserved_tokens }}</span
        >
        <span>Token 上限 {{ budget.max_total_tokens ?? "未设置" }}</span>
      </div>
      <p v-if="budget.unknown_usage_calls">
        部分请求用量未知，计数不能作为精确费用。
      </p>
      <p v-if="budget.dropped_events">
        部分过程记录已省略，预算计数仍按实际准入统计。
      </p>
    </template>
    <p v-for="warning in warnings" :key="warning" role="status">
      {{ warning }}
    </p>
  </aside>
</template>
<style scoped>
.harness-panel {
  border: 1px solid var(--border-color, #e3e7e8);
  border-radius: 10px;
  padding: 12px;
  margin: 8px 0 14px;
  color: #596568;
  font-size: 12px;
}
.budget-values {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  margin-top: 8px;
}
.harness-panel p {
  margin: 8px 0 0;
  color: #906129;
}
</style>
