<script setup lang="ts">
import { ref } from "vue";
import {
  Check,
  ChevronDown,
  LoaderCircle,
  X,
  Wrench,
  CircleMinus,
} from "lucide-vue-next";
import type { ToolCall } from "@/types";
defineProps<{ tools: ToolCall[] }>();
const expanded = ref(true);
const names = {
  requested: "已请求",
  running: "执行中",
  completed: "已完成",
  failed: "执行失败",
  cancelled: "已停止",
  blocked: "已拦截",
  no_effect: "失败，未产生业务效果",
  unknown: "效果待确认",
};
const reasons: Record<string, string> = {
  policy: "权限限制",
  budget: "预算限制",
  loop: "重复调用",
  input: "参数超限",
  state: "运行已结束",
  validation: "参数或工具不可用",
};
</script>
<template>
  <div class="tool-timeline" v-if="tools.length">
    <button
      class="tool-heading"
      @click="expanded = !expanded"
      :aria-expanded="expanded"
    >
      <Wrench :size="14" /><span>工具执行</span
      ><span class="tool-count">{{ tools.length }}</span
      ><ChevronDown :size="14" :class="{ rotated: !expanded }" />
    </button>
    <div v-if="expanded" class="tool-items">
      <div v-for="tool in tools" :key="tool.id" class="tool-row">
        <span :class="['tool-state-icon', tool.status]"
          ><LoaderCircle
            v-if="tool.status === 'running' || tool.status === 'requested'"
            :size="14"
            class="spin" /><Check
            v-else-if="tool.status === 'completed'"
            :size="13" /><X
            v-else-if="tool.status === 'failed'"
            :size="13" /><CircleMinus v-else :size="13" /></span
        ><code>{{ tool.name }}</code
        ><span :class="['tool-state', tool.status]">{{
          names[tool.status]
        }}</span
        ><small v-if="tool.status === 'blocked'">{{
          reasons[tool.reason || ""] || "未获执行准入"
        }}</small
        ><small v-if="tool.scopeId">{{
          tool.parentScopeId ? "子任务" : "根任务"
        }}</small>
        <small v-if="tool.receiptId" class="tool-receipt"
          >凭据 ID {{ tool.receiptId }}</small
        >
      </div>
    </div>
  </div>
</template>
<style scoped>
.tool-state-icon.requested,
.tool-state.requested {
  color: #737d84;
  border-color: #c8d0d4;
}
.tool-state-icon.blocked,
.tool-state.blocked,
.tool-state-icon.unknown,
.tool-state.unknown {
  color: #9b692d;
  border-color: #dec6a5;
}
.tool-state.no_effect {
  color: #815b2f;
}
.tool-row small {
  color: #717b82;
  font-size: 10px;
}
.tool-receipt {
  flex-basis: 100%;
  overflow-wrap: anywhere;
}
</style>
