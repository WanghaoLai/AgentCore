<script setup lang="ts">
defineProps<{ eyebrow?: string; title: string; description: string }>();
</script>
<template>
  <div class="page-heading">
    <div>
      <span v-if="eyebrow" class="eyebrow">{{ eyebrow }}</span>
      <h1>{{ title }}</h1>
      <p>{{ description }}</p>
    </div>
    <div class="page-heading-actions"><slot /></div>
  </div>
</template>
