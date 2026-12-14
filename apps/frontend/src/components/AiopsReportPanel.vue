<script setup lang="ts">
import { ref, watch } from "vue";
import type { AiopsStructuredDiagnosis, ConfirmAiopsDiagnosticCaseRequest } from "@agent-py/api-contracts";
import StructuredDiagnosis from "./StructuredDiagnosis.vue";
import MarkdownContent from "./MarkdownContent.vue";
import UserFeedbackControl from "./UserFeedbackControl.vue";

export interface AiopsReportDisplay {
  readonly id: string;
  readonly title: string;
  readonly content: string;
  readonly createdAt: string | null;
  readonly diagnosis?: AiopsStructuredDiagnosis;
}

const props = defineProps<{
  readonly report: AiopsReportDisplay | null;
  readonly isRunning: boolean;
  readonly hasTask: boolean;
  readonly taskFailed: boolean;
  readonly cancelled?: boolean;
  readonly progressText?: string;
  readonly readOnly?: boolean;
  readonly confirmed?: boolean;
  readonly confirming?: boolean;
}>();
const emit = defineEmits<{ citation: [id: string]; confirm: [body: ConfirmAiopsDiagnosticCaseRequest] }>();
const rootCause = ref("");
const remediation = ref("");
const acknowledged = ref(false);
const markdownOpen = ref(false);
watch(() => props.report?.id, () => {
  rootCause.value = "";
  remediation.value = "";
  acknowledged.value = false;
  markdownOpen.value = false;
});
function confirm(): void {
  if (!acknowledged.value || !rootCause.value.trim() || !remediation.value.trim()) return;
  emit("confirm", { confirmed: true, rootCause: rootCause.value.trim(), remediation: remediation.value.trim() });
}
</script>

<template>
  <section class="aiops-report" aria-label="最终诊断报告" aria-live="polite">
    <header class="aiops-report__header">
      <h3>{{ report?.title || "最终诊断报告" }}</h3>
      <span v-if="report" class="aiops-report__meta">
        最终诊断报告已生成
        <time v-if="report.createdAt" :datetime="report.createdAt">{{ new Date(report.createdAt).toLocaleString("zh-CN") }}</time>
      </span>
      <span v-else-if="isRunning" class="aiops-report__meta">生成中</span>
    </header>
    <article v-if="report" :key="report.id" class="aiops-report__document">
      <StructuredDiagnosis v-if="report.diagnosis" :diagnosis="report.diagnosis" @citation="emit('citation', $event)" />
      <MarkdownContent v-else :content="report.content" mode="report" />
      <details v-if="report.diagnosis" @toggle="markdownOpen = ($event.target as HTMLDetailsElement).open">
        <summary>查看 Markdown 报告</summary>
        <MarkdownContent v-if="markdownOpen" :content="report.content" mode="report" />
      </details>
      <footer v-if="!readOnly">
        <p v-if="confirmed" role="status">已人工确认入库</p>
        <details v-else>
          <summary>人工确认后入库</summary>
          <form @submit.prevent="confirm" class="case-confirmation">
            <p>复核根因和处理建议。确认后案例才参与后续检索。</p>
            <label>确认的根因<textarea v-model="rootCause" aria-label="确认的根因" required maxlength="4000" /></label>
            <label>确认的处理建议<textarea v-model="remediation" aria-label="确认的处理建议" required maxlength="4000" /></label>
            <label class="acknowledge"><input v-model="acknowledged" type="checkbox" />我已复核以上内容</label>
            <button :disabled="isRunning || confirming || !acknowledged || !rootCause.trim() || !remediation.trim()">{{ confirming ? '正在保存' : '确认并保存案例' }}</button>
          </form>
        </details>
        <UserFeedbackControl target-type="diagnostic_report" :target-id="report.id" />
      </footer>
    </article>

    <div v-else-if="isRunning" class="aiops-report__empty">
      <strong>{{ progressText || "正在等待诊断证据汇总" }}</strong>
      <p>报告生成后会自动显示。展开下方调查过程可查看进度。</p>
    </div>
    <div v-else-if="taskFailed" class="aiops-report__empty">
      <strong>诊断失败，未生成报告</strong>
      <p>可展开下方调查过程，检查工具调用和证据后重试。</p>
    </div>
    <div v-else-if="cancelled" class="aiops-report__empty">
      <strong>任务已取消，未生成报告</strong>
    </div>
    <div v-else class="aiops-report__empty">
      <strong>{{ hasTask ? "报告尚未生成" : "等待诊断任务" }}</strong>
      <p>{{ hasTask ? "任务完成后，最终报告会显示在这里。" : "选择历史诊断或发起新任务后，在这里阅读最终报告。" }}</p>
    </div>
  </section>
</template>

<style scoped>
.case-confirmation { display: grid; gap: .6rem; margin-bottom: 1rem; }
.case-confirmation p { margin: 0; font-size: .8rem; }
.case-confirmation label { display: grid; gap: .3rem; font-size: .8rem; min-width: 0; }
.case-confirmation textarea { background: var(--surface); border: 1px solid var(--line-strong); color: var(--text-primary); padding: .5rem; min-width: 0; width: 100%; }
.case-confirmation .acknowledge { display: flex; align-items: center; gap: .5rem; }
.case-confirmation button { background: var(--accent-solid); color: #ffffff; justify-self: start; padding: .6rem; border-radius: .4rem; }
.case-confirmation button:disabled { opacity: .5; cursor: not-allowed; }
details > summary { cursor: pointer; padding: .8rem 0; font-size: .8rem; }
.aiops-report { border-bottom: 1px solid var(--line); display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: auto auto; min-width: 0; overflow: hidden; padding: 1.1rem var(--oncall-gutter, 1.25rem); }
.aiops-report__header { align-items: baseline; display: flex; flex-wrap: wrap; gap: 0.4rem 1rem; justify-content: space-between; }
.aiops-report__header h3 { font-size: 1rem; font-weight: 600; margin: 0; overflow-wrap: anywhere; }
.aiops-report__meta { color: var(--text-secondary); font-size: 0.76rem; }
.aiops-report__meta time { font-variant-numeric: tabular-nums; margin-left: 0.5rem; }
.aiops-report__document { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: auto; margin-top: 1rem; min-height: max-content; min-width: 0; overflow: hidden; }
.aiops-report__document > :deep(.markdown-content) { min-height: 0; overflow-y: auto; overscroll-behavior: contain; }
.aiops-report__document :deep(.diagnosis) { max-width: 66rem; padding: 0.4rem 0 1rem; }
.aiops-report__document :deep(.assessment) { border: 0; border-radius: var(--radius-sm); display: inline-block; }
.aiops-report__document footer, .aiops-report__document > details { border-top: 1px solid var(--line); }
.aiops-report__empty { color: var(--text-secondary); margin-top: 1rem; overflow-wrap: anywhere; }
.aiops-report__empty strong { color: var(--text-primary); font-size: 0.9rem; }
.aiops-report__empty p { font-size: 0.8rem; line-height: 1.55; margin: 0.3rem 0 0; }
</style>
