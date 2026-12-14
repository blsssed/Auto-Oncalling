<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";

import AiopsEvidenceChain from "../components/AiopsEvidenceChain.vue";
import AiopsRunForm from "../components/AiopsRunForm.vue";
import AiopsReportPanel, { type AiopsReportDisplay } from "../components/AiopsReportPanel.vue";
import AiopsTimeline from "../components/AiopsTimeline.vue";
import AppErrorState from "../components/AppErrorState.vue";
import AppLoadingState from "../components/AppLoadingState.vue";
import AsyncStatusBadge from "../components/AsyncStatusBadge.vue";
import { useAiopsStore } from "../stores/aiops";
import { describeAsyncStatus } from "../ui/asyncStatus";

import type { AiopsDiagnosticScope, ConfirmAiopsDiagnosticCaseRequest } from "@agent-py/api-contracts";
const aiops = useAiopsStore();
const center = ref<HTMLElement | null>(null);
const editing = ref(false);
const evidenceOpen = ref(false);
const confirming = ref(false);
const confirmed = computed(() => aiops.diagnosticCases.some(c => c.taskId === aiops.activeDiagnosticId && c.reviewStatus === "confirmed"));

watch(() => aiops.activeDiagnosticId, () => {
  editing.value = false;
  evidenceOpen.value = false;
  if (center.value) center.value.scrollTop = 0;
});

async function locateEvidence(id: string): Promise<void> {
  evidenceOpen.value = true;
  await nextTick();
  const target = document.getElementById(`evidence-${id}`);
  if (!(target instanceof HTMLDetailsElement)) return;
  // 引用也可能位于用户手动收起的证据分组中。
  const group = target.parentElement?.closest("details");
  if (group) group.open = true;
  target.open = true;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: "center", behavior: "auto" });
}
async function confirmCase(body: ConfirmAiopsDiagnosticCaseRequest): Promise<void> {
  confirming.value = true;
  try { await aiops.saveActiveCase(body); } finally { confirming.value = false; }
}
const activeStatus = computed(() => (aiops.isRunning ? "running" : aiops.activeTask?.status ?? "ready"));
const evidenceCount = computed(() => aiops.evidenceChain?.evidence.length ?? 0);
const toolCallCount = computed(() => aiops.evidenceChain?.toolCalls.length ?? 0);
const isEffectivelyRunning = computed(
  () => aiops.isRunning || aiops.activeTask?.status === "running"
);
const activeReport = computed<AiopsReportDisplay | null>(() => {
  const reports = aiops.evidenceChain?.reports ?? [];
  if (reports.length > 0) {
    const report = reports[reports.length - 1];
    if (report) return report;
  }
  for (let index = aiops.liveEvents.length - 1; index >= 0; index -= 1) {
    const event = aiops.liveEvents[index];
    if (event?.type === "report") {
      return { ...event.report, createdAt: event.timestamp };
    }
  }
  return null;
});
const progressText = computed(() => {
  const latest = aiops.liveEvents[aiops.liveEvents.length - 1];
  if (latest?.type === "task.status") return latest.task.message || describeAsyncStatus(latest.task.status).label;
  if (latest?.type === "tool.call") return `${latest.toolCall.name}：${describeAsyncStatus(latest.toolCall.status).label}`;
  return "";
});

onMounted(() => {
  void aiops.initialize().catch(() => undefined);
  aiops.subscribeActiveAlerts();
});

function run(operation: () => Promise<unknown>): void {
  void operation().catch(() => undefined);
}

function startDiagnostic(query: string, alert: Record<string, unknown> | undefined, scope: AiopsDiagnosticScope): void {
  run(() => aiops.runDiagnostic(query, alert, scope));
}
</script>

<template>
  <section class="aiops-view" aria-label="智能诊断工作区">
    <AppLoadingState v-if="aiops.isLoading && aiops.history.length === 0 && !aiops.activeTask" label="正在加载诊断历史" />
    <AppErrorState v-else-if="aiops.errorMessage && aiops.history.length === 0 && !aiops.activeTask" :can-retry="true" :message="aiops.errorMessage" @retry="run(aiops.initialize)" />
    <div v-else class="aiops-view__console">
      <section ref="center" class="aiops-view__center" aria-label="实时诊断">
        <header class="aiops-view__task">
          <div class="aiops-view__actions">
            <AsyncStatusBadge v-if="aiops.activeTask" :status="activeStatus" compact />
            <h2 v-else>发起诊断</h2>
            <button v-if="aiops.isRunning && aiops.activeTask?.backgroundJob && !editing" type="button" class="cancel" @click="run(aiops.cancelActive)">
              取消任务
            </button>
            <button
              v-else-if="aiops.activeTask && !aiops.isRunning"
              type="button"
              aria-controls="manual-diagnosis"
              :aria-expanded="editing"
              @click="editing = !editing"
            >{{ editing ? "收起表单" : "新建诊断" }}</button>
            <RouterLink v-else-if="!aiops.activeTask" to="/aiops/alerts">从告警中选择</RouterLink>
          </div>
          <h2 v-if="aiops.activeTask" class="aiops-view__query">{{ aiops.activeTask.query }}</h2>
          <div v-show="!aiops.activeTask || editing" id="manual-diagnosis">
            <AiopsRunForm :disabled="aiops.isLoading" :is-running="aiops.isRunning" @run="startDiagnostic" />
          </div>
        </header>

        <AiopsReportPanel
          v-if="aiops.activeTask"
          :has-task="true"
          :is-running="isEffectivelyRunning"
          :progress-text="progressText"
          :report="activeReport"
          :task-failed="aiops.activeTask.status === 'failed'"
          :cancelled="aiops.activeTask.status === 'cancelled'"
          :confirmed="confirmed"
          :confirming="confirming"
          @citation="locateEvidence"
          @confirm="body => run(() => confirmCase(body))"
        />
        <details
          v-if="aiops.activeTask"
          class="investigation-process"
          :open="evidenceOpen"
          @toggle="evidenceOpen = ($event.target as HTMLDetailsElement).open"
        >
          <summary>
            调查过程与证据
            <span>{{ aiops.liveEvents.length }} 个事件，{{ evidenceCount }} 条证据，{{ toolCallCount }} 次工具调用</span>
          </summary>
          <template v-if="evidenceOpen">
            <AiopsEvidenceChain v-if="aiops.evidenceChain" :chain="aiops.evidenceChain" />
            <AiopsTimeline v-if="aiops.liveEvents.length || !aiops.evidenceChain" :events="aiops.liveEvents" :is-running="isEffectivelyRunning" />
          </template>
        </details>
      </section>
    </div>
  </section>
</template>

<style scoped>
.aiops-view { background: var(--surface-raised); display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); height: 100%; min-height: 0; overflow: hidden; }
.loading-state, .error-state { align-self: start; margin: var(--oncall-gutter); }
.aiops-view__console { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); min-height: 0; overflow: hidden; }
.aiops-view__center { align-content: start; display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: auto auto auto; overflow: auto; overscroll-behavior: contain; }
.aiops-view__center > * { min-height: min-content; min-width: 0; }
.aiops-view__task { border-bottom: 1px solid var(--line); padding: 0.85rem var(--oncall-gutter); }
.aiops-view__actions { align-items: center; display: flex; flex-wrap: wrap; gap: 0.55rem; justify-content: space-between; }
.aiops-view__actions :is(button, a) { align-items: center; border: 1px solid var(--line-strong); border-radius: var(--radius-sm); color: var(--accent-strong); display: inline-flex; font-size: 0.82rem; font-weight: 600; min-height: 2.1rem; padding: 0 0.7rem; text-decoration: none; }
.aiops-view__actions :is(button, a):hover { background: var(--surface-hover); border-color: var(--accent-border); }
.aiops-view__actions .cancel { color: var(--status-danger-text); }
h2 { font-size: 1rem; font-weight: 600; line-height: 1.55; margin: 0; overflow-wrap: anywhere; }
.aiops-view__query { font-size: 0.94rem; margin-top: 0.45rem; max-width: 72rem; }
.investigation-process > summary { border-bottom: 1px solid var(--line); cursor: pointer; font-size: 0.9rem; font-weight: 600; padding: 1rem var(--oncall-gutter); }
.investigation-process > summary span { color: var(--text-secondary); font-size: 0.78rem; font-weight: 400; margin-left: 0.7rem; }
@media (max-width: 560px) {
  .aiops-view__task { padding-block: 0.65rem; }
  .aiops-view__actions :is(button, a) { min-height: 2.5rem; }
  .investigation-process > summary span { display: block; margin: 0.35rem 0 0 1rem; }
}
</style>
