<script setup lang="ts">
import { taskStatuses } from "@/utils/tasks";
defineProps<{ status: keyof typeof taskStatuses }>();
</script>

<template>
  <span class="task-status" :class="status">{{ taskStatuses[status] }}</span>
</template>

<style scoped>
.task-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: 20px;
  background: #eef1f6;
  color: #48566d;
  font-size: 12px;
  white-space: nowrap;
}
.task-status::before {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  content: "";
}
.running {
  color: #315ab2;
  background: #eaf1ff;
}
.succeeded {
  color: #247455;
  background: #e7f5ed;
}
.needs_review,
.cancelling,
.interrupted {
  color: #886023;
  background: #fff3df;
}
.failed,
.timed_out {
  color: #a2454f;
  background: #fceef0;
}
</style>
