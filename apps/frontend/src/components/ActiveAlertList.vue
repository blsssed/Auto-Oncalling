<script setup lang="ts">
import { RefreshCw } from "lucide-vue-next";
import type { ActiveAlert } from "@agent-py/api-contracts";

import { describeAsyncStatus } from "../ui/asyncStatus";
import AppEmptyState from "./AppEmptyState.vue";
import AppErrorState from "./AppErrorState.vue";
import AppLoadingState from "./AppLoadingState.vue";

const emit = defineEmits<{ diagnose: [alert: ActiveAlert]; refresh: [] }>();
defineProps<{
  readonly alerts: readonly ActiveAlert[];
  readonly errorMessage: string | null;
  readonly isLoading: boolean;
  readonly diagnosisBusy?: boolean;
}>();

const startFormatter = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit"
});

function formatStart(value: string): string {
  const start = new Date(value);
  return Number.isNaN(start.getTime()) ? "时间未知" : startFormatter.format(start);
}

function alertStatus(status: string): string {
  switch (status.toLowerCase()) {
    case "active":
    case "firing": return "告警中";
    case "pending": return "等待中";
    case "suppressed": return "已抑制";
    case "unprocessed": return "未处理";
    default: return status || "未知";
  }
}

function isDiagnosing(alert: ActiveAlert): boolean {
  return alert.diagnosisStatus === "accepted" || alert.diagnosisStatus === "running";
}
</script>

<template>
  <section class="active-alert-list" aria-label="活跃外部告警">
    <header>
      <h2>活跃告警 <span v-if="!isLoading && errorMessage === null">{{ alerts.length }} 条</span></h2>
      <button :disabled="isLoading" type="button" aria-label="刷新活跃告警" @click="emit('refresh')">
        <RefreshCw :size="14" aria-hidden="true" />刷新
      </button>
    </header>
    <AppLoadingState v-if="isLoading" label="正在刷新活跃告警" />
    <AppErrorState v-else-if="errorMessage !== null" :can-retry="true" :message="errorMessage" @retry="emit('refresh')" />
    <AppEmptyState
      v-else-if="alerts.length === 0"
      detail="新告警触发后会自动显示在这里。"
      title="当前没有活跃告警"
    >
      <template #action>
        <button type="button" @click="emit('refresh')">刷新告警</button>
      </template>
    </AppEmptyState>
    <template v-else>
      <p v-if="diagnosisBusy" class="busy" role="status">当前诊断尚未结束，请在诊断台查看进度。</p>
      <table aria-label="活跃告警列表">
        <thead>
          <tr>
            <th scope="col" class="severity">级别</th>
            <th scope="col">告警与摘要</th>
            <th scope="col" class="service">服务</th>
            <th scope="col" class="start">开始时间</th>
            <th scope="col" class="state">状态</th>
            <th scope="col" class="diagnosis-status">自动诊断</th>
            <th scope="col" class="action">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="alert in alerts" :key="alert.id">
            <td class="severity" :data-severity="alert.severity.toLowerCase()">{{ alert.severity || "未知" }}</td>
            <th scope="row" class="signal">
              {{ alert.alertName }}
              <p v-if="alert.summary">{{ alert.summary }}</p>
            </th>
            <td class="service">{{ alert.service || "未指定服务" }}</td>
            <td class="start">{{ formatStart(alert.startsAt) }}</td>
            <td class="state">{{ alertStatus(alert.status) }}</td>
            <td class="diagnosis-status">
              <template v-if="alert.diagnosisStatus">
                <span aria-hidden="true">自动诊断 </span>{{ describeAsyncStatus(alert.diagnosisStatus).label }}
              </template>
              <span v-else class="unassigned">—</span>
            </td>
            <td class="action">
              <button
                type="button"
                :aria-label="`诊断 ${alert.alertName}`"
                :disabled="diagnosisBusy || isDiagnosing(alert)"
                @click="emit('diagnose', alert)"
              >{{ isDiagnosing(alert) ? "诊断中" : "诊断" }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </template>
  </section>
</template>

<style scoped>
.active-alert-list { container-type: inline-size; min-width: 0; }
header { align-items: center; display: flex; justify-content: space-between; padding: 0.75rem var(--oncall-gutter); }
h2 { font-size: 0.95rem; margin: 0; }
h2 span { color: var(--text-secondary); font-size: 0.8rem; font-weight: 400; margin-left: 0.4rem; }
button { align-items: center; border: 1px solid var(--line-strong); border-radius: var(--radius-sm); display: inline-flex; font-size: 0.8rem; gap: 0.4rem; justify-content: center; min-height: 2rem; padding: 0 0.65rem; }
button:hover:not(:disabled) { background: var(--accent-soft); border-color: var(--accent-border); color: var(--accent-strong); }
button:disabled { color: var(--text-secondary); cursor: not-allowed; }
.loading-state, .error-state, .empty-state, .busy { margin: 0.75rem var(--oncall-gutter); }
.busy { color: var(--text-secondary); }
table { border-collapse: collapse; font-size: 0.81rem; line-height: 1.5; table-layout: fixed; text-align: left; width: 100%; }
th, td { border-bottom: 1px solid var(--line); overflow-wrap: anywhere; padding: 0.8rem 0.45rem; }
thead th { background: var(--surface-inset); color: var(--text-secondary); font-size: 0.77rem; font-weight: 500; padding-block: 0.52rem; position: sticky; top: 0; }
tbody tr:is(:hover, :focus-within) { background: var(--surface-hover); }
.severity { grid-area: severity; padding-left: var(--oncall-gutter); width: 7rem; }
td.severity { color: var(--text-secondary); font-weight: 600; }
td.severity[data-severity="critical"], td.severity[data-severity="high"] { color: var(--status-danger-text); }
td.severity[data-severity="warning"], td.severity[data-severity="medium"] { color: var(--status-waiting-text); }
.signal { font-size: 0.88rem; font-weight: 600; grid-area: signal; }
.signal p { color: var(--text-secondary); font-size: 0.8rem; font-weight: 400; margin: 0.12rem 0 0; }
.service { grid-area: service; width: 15%; }
.start { color: var(--text-secondary); font-variant-numeric: tabular-nums; grid-area: start; width: 7.5rem; }
.state { grid-area: state; width: 5rem; }
.diagnosis-status { grid-area: diagnosis; width: 6rem; }
.diagnosis-status span:not(.unassigned) { display: none; }
.action { grid-area: action; padding-right: var(--oncall-gutter); text-align: center; width: 6.5rem; }
.action button:not(:disabled) { border-color: var(--accent-border); color: var(--accent-strong); font-weight: 600; }
@container (max-width: 54rem) {
  header { padding-block: 0.45rem; }
  button { min-height: 2.5rem; }
  thead { clip-path: inset(50%); height: 1px; overflow: hidden; position: absolute; width: 1px; }
  table, tbody { display: block; }
  tbody tr {
    align-items: center;
    border-top: 1px solid var(--line);
    display: grid;
    gap: 0.4rem 0.75rem;
    grid-template-areas: "severity service action" "signal signal signal" "state diagnosis start";
    grid-template-columns: 4.4rem minmax(0, 1fr) 5.7rem;
    padding: 0.65rem var(--oncall-gutter) 0.9rem;
  }
  tbody tr > [class] { border: 0; min-width: 0; padding: 0; width: auto; }
  .state, .start, .diagnosis-status { color: var(--text-secondary); font-size: 0.76rem; }
  .diagnosis-status span:not(.unassigned) { display: inline; }
  .unassigned { display: none; }
  .action, .start { text-align: right; }
}
</style>
