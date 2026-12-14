import { ref } from "vue";
import { defineStore } from "pinia";

import type {
  ActiveAlert,
  AiopsDiagnosticCase,
  AiopsDiagnosticEvidenceChain,
  AiopsDiagnosticSummary,
  CreateAiopsDiagnosticRequest,
  AiopsDiagnosticScope,
  ConfirmAiopsDiagnosticCaseRequest,
  SseEvent
} from "@agent-py/api-contracts";

import { ApiClientError } from "../api/apiClient";
import { createAiopsClient, type AiopsClient } from "../aiops/aiopsClient";
import { useFeedbackStore } from "./feedback";
import { toUserFacingError } from "../ui/userFacingError";

let clientFactory: () => AiopsClient = createAiopsClient;

export function setAiopsClientFactoryForTests(factory: (() => AiopsClient) | null): void {
  clientFactory = factory ?? createAiopsClient;
}

export const useAiopsStore = defineStore("aiops", () => {
  const client = clientFactory();
  const history = ref<readonly AiopsDiagnosticSummary[]>([]);
  const activeAlerts = ref<readonly ActiveAlert[]>([]);
  const diagnosticCases = ref<readonly AiopsDiagnosticCase[]>([]);
  const alertsErrorMessage = ref<string | null>(null);
  const alertsLoading = ref(false);
  const activeDiagnosticId = ref<string | null>(null);
  const activeTask = ref<AiopsDiagnosticSummary | null>(null);
  const evidenceChain = ref<AiopsDiagnosticEvidenceChain | null>(null);
  const liveEvents = ref<SseEvent[]>([]);
  const isLoading = ref(false);
  const isRunning = ref(false);
  const errorMessage = ref<string | null>(null);
  const savedCaseDocumentId = ref<string | null>(null);
  let stopAlertStream: (() => void) | null = null;
  let diagnosticController: AbortController | null = null;

  function reportError(error: unknown): void {
    const message = toUserFacingError(error);
    errorMessage.value = message;
    useFeedbackStore().showError(message);
  }

  function upsertHistory(task: AiopsDiagnosticSummary): void {
    history.value = [task, ...history.value.filter((item) => item.id !== task.id)]
      .sort((left, right) => right.updatedAt.localeCompare(left.updatedAt));
  }

  async function reloadHistory(signal?: AbortSignal): Promise<void> {
    const { items } = await client.listDiagnostics();
    if (!signal?.aborted) history.value = items;
  }

  async function reloadActiveAlerts(): Promise<void> {
    alertsLoading.value = true;
    alertsErrorMessage.value = null;
    try {
      activeAlerts.value = (await client.listActiveAlerts()).items;
    } catch (error) {
      activeAlerts.value = [];
      alertsErrorMessage.value = "暂时无法获取活跃告警。";
    } finally {
      alertsLoading.value = false;
    }
  }

  async function reloadDiagnosticCases(signal?: AbortSignal): Promise<void> {
    const { items } = await client.listDiagnosticCases();
    if (!signal?.aborted) diagnosticCases.value = items;
  }

  function subscribeActiveAlerts(): void {
    const streamAlerts = client.streamActiveAlerts;
    if (streamAlerts === undefined || stopAlertStream !== null) return;
    // 用 AbortController 中止底层 fetch：仅设置标志位时，挂起中的
    // for-await 会一直等下一条事件，SSE 连接无法及时关闭。
    const controller = new AbortController();
    let active = true;
    stopAlertStream = () => {
      active = false;
      controller.abort();
      stopAlertStream = null;
    };
    void (async () => {
      try {
        for await (const event of streamAlerts({ signal: controller.signal })) {
          if (!active) return;
          if (event.type === "alerts.snapshot") {
            activeAlerts.value = event.items;
            alertsErrorMessage.value = null;
          }
        }
      } catch {
        if (active) alertsErrorMessage.value = "实时告警连接中断。";
      } finally {
        if (active) stopAlertStream = null;
      }
    })();
  }

  async function loadEvidenceChain(diagnosticId: string, signal?: AbortSignal): Promise<void> {
    const chain = await client.getEvidenceChain(diagnosticId);
    if (signal?.aborted) return;
    evidenceChain.value = chain;
    activeDiagnosticId.value = chain.task.id;
    activeTask.value = chain.task;
    upsertHistory(chain.task);
  }

  // 只停止本地回放，不取消后端持久任务。中止后到达的旧响应不能覆盖新的选择。
  function stopDiagnosticStream(): void {
    diagnosticController?.abort();
    diagnosticController = null;
    isRunning.value = false;
  }

  function reset(): void {
    stopDiagnosticStream();
    stopAlertStream?.();
    stopAlertStream = null;
    history.value = [];
    activeAlerts.value = [];
    diagnosticCases.value = [];
    alertsErrorMessage.value = null;
    alertsLoading.value = false;
    activeDiagnosticId.value = null;
    activeTask.value = null;
    evidenceChain.value = null;
    liveEvents.value = [];
    isLoading.value = false;
    errorMessage.value = null;
    savedCaseDocumentId.value = null;
  }

  async function followDiagnostic(id: string, signal: AbortSignal): Promise<void> {
    try {
      for await (const event of client.streamDiagnostic(id, { signal })) {
        if (signal.aborted) return;
        liveEvents.value.push(event);
        if (event.type === "error") {
          reportError(new ApiClientError(event.error));
        }
      }
    } catch (error) {
      if (!signal.aborted) reportError(error);
    }
    if (signal.aborted) return;
    // 即使 SSE 断开，仍从持久化结果恢复报告与引用；列表失败不能中断证据回载。
    const results = await Promise.allSettled([
      loadEvidenceChain(id, signal), reloadHistory(signal), reloadDiagnosticCases(signal)
    ]);
    if (signal.aborted) return;
    const failure = results.find(result => result.status === "rejected");
    if (failure) reportError(failure.reason);
    diagnosticController = null;
    isRunning.value = false;
  }

  async function startDiagnostic(
    request: CreateAiopsDiagnosticRequest
  ): Promise<{ finished: Promise<void> } | null> {
    if (isRunning.value) return null;
    diagnosticController = new AbortController();
    const { signal } = diagnosticController;
    isRunning.value = true;
    errorMessage.value = null;
    try {
      const created = await client.createDiagnostic(request);
      if (signal.aborted) return null;
      liveEvents.value = [];
      evidenceChain.value = null;
      activeDiagnosticId.value = created.id;
      activeTask.value = created;
      upsertHistory(created);
      return { finished: followDiagnostic(created.id, signal) };
    } catch (error) {
      if (!signal.aborted) {
        stopDiagnosticStream();
        reportError(error);
      }
      return null;
    }
  }

  async function runDiagnostic(
    query: string,
    alert?: Record<string, unknown>,
    scope?: AiopsDiagnosticScope
  ): Promise<void> {
    const run = await startDiagnostic({
      query,
      ...(alert === undefined ? {} : { alert }),
      ...(scope === undefined ? {} : { scope })
    });
    await run?.finished;
  }

  // 告警入口只等待创建确认；后续回放由工作区 store 持有，切到诊断台不重开流。
  async function diagnoseAlert(alert: ActiveAlert): Promise<boolean> {
    const query = `排查活跃告警：${alert.alertName}，服务：${alert.service}，级别：${alert.severity}。${alert.summary}`;
    const run = await startDiagnostic({
      query,
      alert: {
        ...alert.context,
        alertSource: alert.source,
        alertName: alert.alertName,
        service: alert.service,
        severity: alert.severity,
        status: alert.status,
        startsAt: alert.startsAt
      }
    });
    return run !== null;
  }

  return {
    activeDiagnosticId,
    activeAlerts,
    activeTask,
    diagnosticCases,
    alertsErrorMessage,
    alertsLoading,
    errorMessage,
    evidenceChain,
    history,
    isLoading,
    isRunning,
    liveEvents,
    savedCaseDocumentId,
    subscribeActiveAlerts,
    initialize: async (): Promise<void> => {
      if (isRunning.value) return;
      isLoading.value = true;
      errorMessage.value = null;
      try {
        await reloadHistory();
      } catch (error) {
        reset();
        reportError(error);
        throw error;
      } finally {
        isLoading.value = false;
      }
      await Promise.all([reloadActiveAlerts(), reloadDiagnosticCases().catch(() => undefined)]);
    },
    selectDiagnostic: async (diagnosticId: string): Promise<void> => {
      if (isRunning.value && activeDiagnosticId.value === diagnosticId) return;
      stopDiagnosticStream();
      isLoading.value = true;
      errorMessage.value = null;
      liveEvents.value = [];
      try {
        await loadEvidenceChain(diagnosticId);
      } catch (error) {
        evidenceChain.value = null;
        reportError(error);
        throw error;
      } finally {
        isLoading.value = false;
      }
    },
    diagnoseAlert,
    refreshActiveAlerts: reloadActiveAlerts,
    refreshDiagnosticCases: () => reloadDiagnosticCases(),
    runDiagnostic,
    cancelActive: async (): Promise<void> => {
      const task = activeTask.value;
      if (!task?.backgroundJob || client.cancelBackgroundJob === undefined) return;
      try {
        await client.cancelBackgroundJob(task.backgroundJob.id);
        if (activeDiagnosticId.value !== task.id) return;
        stopDiagnosticStream();
        await Promise.all([reloadHistory(), loadEvidenceChain(task.id)]);
      } catch (error) {
        reportError(error);
        throw error;
      }
    },
    saveActiveCase: async (confirmation: ConfirmAiopsDiagnosticCaseRequest): Promise<void> => {
      if (activeDiagnosticId.value === null) return;
      try {
        const saved = await client.saveDiagnosticCase(activeDiagnosticId.value, confirmation);
        savedCaseDocumentId.value = saved.document.id;
        await reloadDiagnosticCases();
      } catch (error) {
        reportError(error);
        throw error;
      }
    },
    reset
  };
});
