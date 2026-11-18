<script setup lang="ts">
import { Compass, ArrowLeft } from "lucide-vue-next";
</script>
<template>
  <div class="not-found">
    <Compass :size="56" :stroke-width="1.2" /><span class="eyebrow"
      >404 · A DIFFERENT PATH</span
    >
    <h1>这个页面，暂时不在地图上。</h1>
    <p>回到工作台，继续下一次探索。</p>
    <router-link to="/workbench" class="primary-link"
      ><ArrowLeft :size="16" />返回工作台</router-link
    >
  </div>
</template>
