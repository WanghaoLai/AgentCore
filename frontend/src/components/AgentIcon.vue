<script setup lang="ts">
import { Bot, Code2, ChartNoAxesCombined, Feather } from "lucide-vue-next";
withDefaults(defineProps<{ kind?: string; size?: string }>(), {
  kind: "general",
  size: "",
});
const icons = {
  general: Bot,
  code: Code2,
  data: ChartNoAxesCombined,
  write: Feather,
};
</script>
<template>
  <span
    :class="[
      'agent-icon',
      `agent-icon--${kind}`,
      size && `agent-icon--${size}`,
    ]"
    ><component
      :is="icons[kind as keyof typeof icons] || Bot"
      :size="size === 'small' ? 17 : size === 'large' ? 27 : 22"
      :stroke-width="1.7"
  /></span>
</template>
