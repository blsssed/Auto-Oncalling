<script setup lang="ts">
import { onBeforeUnmount } from "vue";

import AiopsSubNav from "../components/AiopsSubNav.vue";
import { useAiopsStore } from "../stores/aiops";

const aiops = useAiopsStore();

// 只有离开整个 AI 运维中心时才清空状态；工作区内切换页签保留进行中的诊断。
onBeforeUnmount(() => {
  aiops.reset();
});
</script>

<template>
  <div class="aiops-workspace">
    <AiopsSubNav duty />
    <div class="aiops-workspace__body"><RouterView /></div>
  </div>
</template>

<style scoped>
.aiops-workspace { --oncall-gutter: clamp(1rem, 2.4vw, 1.6rem); background: var(--surface-raised); display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); height: 100%; min-height: 0; overflow: hidden; }
.aiops-workspace__body { min-height: 0; overflow: hidden; }
</style>
