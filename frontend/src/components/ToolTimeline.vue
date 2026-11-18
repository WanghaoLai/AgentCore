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
  running: "执行中",
  completed: "已完成",
  failed: "执行失败",
  cancelled: "已停止",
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
            v-if="tool.status === 'running'"
            :size="14"
            class="spin" /><Check
            v-else-if="tool.status === 'completed'"
            :size="13" /><X
            v-else-if="tool.status === 'failed'"
            :size="13" /><CircleMinus v-else :size="13" /></span
        ><code>{{ tool.name }}</code
        ><span :class="['tool-state', tool.status]">{{
          names[tool.status]
        }}</span>
      </div>
    </div>
  </div>
</template>
