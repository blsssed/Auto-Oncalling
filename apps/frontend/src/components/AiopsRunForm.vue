<script setup lang="ts">
import { ref } from "vue";
import type { AiopsDiagnosticScope } from "@agent-py/api-contracts";

const emit = defineEmits<{ run: [query: string, alert: Record<string, unknown> | undefined, scope: AiopsDiagnosticScope] }>();
defineProps<{ readonly disabled: boolean; readonly isRunning: boolean }>();

const query = ref("");
const alertText = ref("");
const service = ref("");
const incidentId = ref("");
const traceId = ref("");
const from = ref("");
const to = ref("");
const validationMessage = ref<string | null>(null);

function submit(): void {
  const trimmedQuery = query.value.trim();
  if (trimmedQuery.length === 0) {
    validationMessage.value = "请描述需要排查的运行信号。";
    return;
  }
  let alert: Record<string, unknown> | undefined;
  if (alertText.value.trim().length > 0) {
    try {
      const parsed: unknown = JSON.parse(alertText.value);
      if (parsed === null || Array.isArray(parsed) || typeof parsed !== "object") {
        throw new Error();
      }
      alert = parsed as Record<string, unknown>;
    } catch {
      validationMessage.value = "告警上下文必须是有效的 JSON 对象。";
      return;
    }
  }
  validationMessage.value = null;
  const scope: AiopsDiagnosticScope = {
    ...(service.value.trim() ? { service: service.value.trim() } : {}),
    ...(incidentId.value.trim() ? { incidentId: incidentId.value.trim() } : {}),
    ...(traceId.value.trim() ? { traceId: traceId.value.trim() } : {}),
    ...(from.value ? { from: new Date(from.value).toISOString() } : {}),
    ...(to.value ? { to: new Date(to.value).toISOString() } : {})
  };
  if (scope.from && scope.to && scope.from >= scope.to) {
    validationMessage.value = "起始时间必须早于结束时间。";
    return;
  }
  emit("run", trimmedQuery, alert, scope);
}
</script>

<template>
  <form class="aiops-run-form" @submit.prevent="submit">
    <label>诊断问题<textarea v-model="query" :disabled="disabled || isRunning" aria-label="诊断问题" placeholder="例如：排查结算服务 API 延迟升高" rows="3" /></label>
    <details class="scope-fields">
      <summary>事故范围与告警上下文</summary>
      <fieldset :disabled="disabled || isRunning">
        <label>服务<input v-model="service" aria-label="服务" placeholder="checkout" /></label>
        <label>事故 ID<input v-model="incidentId" aria-label="事故 ID" /></label>
        <label>Trace ID<input v-model="traceId" aria-label="Trace ID" /></label>
        <label>起始时间<input v-model="from" type="datetime-local" aria-label="起始时间" /></label>
        <label>结束时间<input v-model="to" type="datetime-local" aria-label="结束时间" /></label>
      </fieldset>
      <p>默认告警前后各 15 分钟；无告警时间时查询最近 30 分钟。请提供至少一个定位条件。</p>
      <label>告警上下文（可选 JSON）<textarea v-model="alertText" :disabled="disabled || isRunning" aria-label="告警上下文" placeholder='{"service":"checkout","severity":"high"}' rows="3" /></label>
    </details>
    <p v-if="validationMessage" class="aiops-run-form__error" role="alert">{{ validationMessage }}</p>
    <button :disabled="disabled || isRunning" type="submit">{{ isRunning ? "诊断执行中" : "开始诊断" }}</button>
  </form>
</template>

<style scoped>
.aiops-run-form { display: grid; gap: 0.9rem; grid-template-columns: minmax(0, 1fr); max-width: 52rem; padding: 1rem 0; }
label { color: var(--text-secondary); display: grid; font-size: 0.78rem; font-weight: 600; gap: 0.4rem; }
fieldset { border: 0; display: grid; gap: .6rem; grid-template-columns: repeat(auto-fit, minmax(min(14rem, 100%), 1fr)); margin: 0; min-width: 0; padding: .75rem 0; }
.scope-fields summary { font-size: .8rem; cursor: pointer; }
.scope-fields p { color: var(--text-tertiary); font-size: .75rem; line-height: 1.5; }
input { background: var(--surface-raised); border: 1px solid var(--line); border-radius: .4rem; color: var(--text-primary); padding: .5rem; width: 100%; min-width: 0; }
textarea { min-width: 0; width: 100%; background: var(--surface-raised); border: 1px solid var(--line-strong); border-radius: 0.45rem; color: var(--text-primary); line-height: 1.5; padding: 0.6rem; resize: vertical; }
textarea:focus { border-color: var(--accent); outline: 3px solid var(--accent-focus); }
button { align-items: center; background: var(--accent-solid); border-radius: 0.45rem; color: white; display: inline-flex; font-size: 0.82rem; font-weight: 600; gap: 0.4rem; justify-self: start; min-height: 2.5rem; padding: 0 0.8rem; }
button:hover:not(:disabled) { filter: brightness(1.08); }
button:disabled { cursor: not-allowed; opacity: 0.6; }
.aiops-run-form__error { color: var(--danger); font-size: 0.8rem; margin: 0; }
</style>
