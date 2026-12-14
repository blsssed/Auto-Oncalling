// @vitest-environment jsdom

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";
import type { Router } from "vue-router";

import type { ActiveAlert, AiopsDiagnosticCase, AiopsDiagnosticEvidenceChain, AiopsDiagnosticSummary, SseEvent } from "@agent-py/api-contracts";

import type { AiopsClient } from "../src/aiops/aiopsClient";
import App from "../src/App.vue";
import { ApiClientError } from "../src/api/apiClient";
import { createAppRouter } from "../src/router";
import { setAiopsClientFactoryForTests, useAiopsStore } from "../src/stores/aiops";
import AiopsAlertsView from "../src/views/AiopsAlertsView.vue";
import AiopsCasesView from "../src/views/AiopsCasesView.vue";
import AiopsHistoryView from "../src/views/AiopsHistoryView.vue";

const alert: ActiveAlert = {
  id: "fingerprint-checkout-latency",
  source: "local-alertmanager",
  alertName: "CheckoutLatencyHigh",
  service: "checkout",
  severity: "critical",
  status: "active",
  startsAt: "2026-07-10T08:00:00Z",
  summary: "Checkout latency is above the SLO.",
  labels: { alertname: "CheckoutLatencyHigh", service: "checkout" },
  annotations: { summary: "Checkout latency is above the SLO." },
  context: { fingerprint: "fingerprint-checkout-latency" }
};

const task: AiopsDiagnosticSummary = {
  id: "diagnostic_1", ownerUserId: "user_1", status: "succeeded", query: "Inspect latency", inputPayload: {}, resultPayload: {}, createdAt: "2026-07-10T08:00:00Z", updatedAt: "2026-07-10T08:00:02Z", completedAt: "2026-07-10T08:00:02Z", reports: []
};

const diagnosticCase: AiopsDiagnosticCase = {
  id: "case_1", ownerUserId: "user_1", taskId: "diagnostic_1", reportId: "report_1", documentId: "doc_1", indexTaskId: "index_1", alertName: "CheckoutLatencyHigh", service: "checkout", keywords: ["checkout"], rootCause: "", remediation: "", summary: "案例摘要", evidenceIds: [], createdAt: "2026-07-10T08:00:00Z"
};

afterEach(() => {
  setAiopsClientFactoryForTests(null);
  vi.unstubAllGlobals();
});

function fakeClient(): AiopsClient {
  const chain: AiopsDiagnosticEvidenceChain = { task, steps: [], toolCalls: [], evidence: [], reports: [], reportEvidenceLinks: [], checkpoints: [] };
  return {
    createDiagnostic: async () => task,
    getEvidenceChain: async () => chain,
    listActiveAlerts: async () => ({ items: [alert] }),
    listDiagnosticCases: async () => ({ items: [diagnosticCase] }),
    listDiagnostics: async () => ({ items: [task] }),
    saveDiagnosticCase: async () => { throw new Error("not used"); },
    streamDiagnostic: async function* (): AsyncIterable<SseEvent> { yield { id: "complete", type: "complete", channel: "aiops", timestamp: "2026-07-10T08:00:02Z" }; }
  };
}

async function mountView(view: typeof AiopsAlertsView | typeof AiopsCasesView | typeof AiopsHistoryView): Promise<{ wrapper: ReturnType<typeof mount>; router: Router }> {
  setAiopsClientFactoryForTests(() => fakeClient());
  setActivePinia(createPinia());
  const router = createAppRouter({
    initialize: vi.fn().mockResolvedValue(undefined),
    isAuthenticated: () => true
  });
  const wrapper = mount(view, { global: { plugins: [router] } });
  await flushPromises();
  return { wrapper, router };
}

function gate() {
  let open!: () => void;
  const waiting = new Promise<void>(resolve => { open = resolve; });
  return { waiting, open };
}

async function mountWorkspace(path: string, client: AiopsClient) {
  setAiopsClientFactoryForTests(() => client);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
    ok: true, data: { service: "test", status: "ok", version: "test" }
  }))));
  const pinia = createPinia();
  const router = createAppRouter({ initialize: async () => undefined, isAuthenticated: () => true });
  await router.push(path);
  const wrapper = mount(App, {
    attachTo: document.body,
    global: { plugins: [pinia, router], stubs: { UserFeedbackControl: true } }
  });
  onTestFinished(() => wrapper.unmount());
  await flushPromises();
  return { wrapper, router, store: useAiopsStore(pinia) };
}

describe("aiops sub views", () => {
  it.each(["/aiops/alerts", "/aiops/overview"])(
    "opens a single accepted diagnosis from %s before SSE ends and retains report citations",
    async (path) => {
      const accepted = gate();
      const reportReady = gate();
      const complete = gate();
      const scroll = vi.fn();
      Object.defineProperty(HTMLDetailsElement.prototype, "scrollIntoView", { configurable: true, value: scroll });
      onTestFinished(() => { Reflect.deleteProperty(HTMLDetailsElement.prototype, "scrollIntoView"); });
      const createdAt = task.updatedAt;
      const reportId = "report_1";
      const evidenceId = "evidence_1";
      const excerpt = "Checkout latency is above the SLO.";
      const chain: AiopsDiagnosticEvidenceChain = {
        task, steps: [], toolCalls: [], checkpoints: [],
        evidence: [{
          id: evidenceId, taskId: task.id, stepId: null, toolCallId: null, kind: "alert",
          source: alert.source, summary: excerpt, payload: {}, createdAt
        }],
        reports: [{
          id: reportId, title: "已保存的报告", content: "Checkout", payload: {}, evidenceIds: [evidenceId], createdAt,
          diagnosis: {
            version: 1, assessment: "supported", summary: "结算延迟",
            hypotheses: [{
              id: "hypothesis_1", title: "请求延迟", supportingEvidence: [{ evidenceId, excerpt }], opposingEvidence: []
            }],
            missingInformation: [], recommendations: [], verificationSteps: []
          }
        }],
        reportEvidenceLinks: [{ id: "link_1", taskId: task.id, reportId, evidenceId, createdAt }]
      };
      const client = fakeClient();
      const createDiagnostic = vi.fn(async () => {
        await accepted.waiting;
        return { ...task, status: "accepted" as const, completedAt: null };
      });
      const listDiagnostics = vi.fn(client.listDiagnostics);
      const getEvidenceChain = vi.fn(async () => chain);
      const streamDiagnostic = vi.fn(async function* (): AsyncIterable<SseEvent> {
        await reportReady.waiting;
        yield {
          id: "report", type: "report", channel: "aiops", timestamp: createdAt,
          report: { id: reportId, title: "实时报告", content: "Checkout", format: "markdown" }
        };
        await complete.waiting;
        yield { id: "complete", type: "complete", channel: "aiops", timestamp: createdAt };
      });
      const { wrapper, router, store } = await mountWorkspace(path, {
        ...client, createDiagnostic, getEvidenceChain, listDiagnostics, streamDiagnostic
      });
      const diagnose = wrapper.get('button[aria-label="诊断 CheckoutLatencyHigh"]');
      await diagnose.trigger("click");
      await diagnose.trigger("click");
      expect(createDiagnostic).toHaveBeenCalledTimes(1);
      expect(router.currentRoute.value.path).toBe(path);

      accepted.open();
      await flushPromises();
      expect(router.currentRoute.value.path).toBe("/aiops");
      expect(store.activeDiagnosticId).toBe(task.id);
      expect(store.isRunning).toBe(true);
      expect(streamDiagnostic).toHaveBeenCalledTimes(1);
      expect(listDiagnostics).toHaveBeenCalledTimes(1);

      reportReady.open();
      await flushPromises();
      expect(wrapper.text()).toContain("实时报告");
      expect(getEvidenceChain).not.toHaveBeenCalled();

      complete.open();
      await flushPromises();
      expect(store.isRunning).toBe(false);
      expect(getEvidenceChain).toHaveBeenCalledWith(task.id);
      expect(wrapper.text()).toContain("已保存的报告");
      await wrapper.get(".diagnosis button").trigger("click");
      await flushPromises();
      expect(wrapper.get("#evidence-evidence_1").attributes("open")).toBeDefined();
      expect(scroll).toHaveBeenCalled();
    }
  );

  it("keeps the operator on the alert list with an actionable error when creation fails", async () => {
    const client = fakeClient();
    const streamDiagnostic = vi.fn(client.streamDiagnostic);
    const { wrapper, router, store } = await mountWorkspace("/aiops/alerts", {
      ...client, streamDiagnostic,
      createDiagnostic: async () => {
        throw new ApiClientError({ code: "SYSTEM_UNAVAILABLE", category: "system", httpStatus: 503, message: "请稍后重试诊断。" });
      }
    });
    await wrapper.get('button[aria-label="诊断 CheckoutLatencyHigh"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.path).toBe("/aiops/alerts");
    expect(wrapper.get('[role="alert"]').text()).toContain("请稍后重试诊断。");
    expect(store.isRunning).toBe(false);
    expect(streamDiagnostic).not.toHaveBeenCalled();
  });

  it("renders real alerts in the workspace and routes to the console on diagnose", async () => {
    const { wrapper, router } = await mountView(AiopsAlertsView);

    expect(wrapper.text()).toContain("CheckoutLatencyHigh");
    await wrapper.get('button[aria-label="诊断 CheckoutLatencyHigh"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.path).toBe("/aiops");
  });

  it("renders the case library and opens the console when a case is selected", async () => {
    const { wrapper, router } = await mountView(AiopsCasesView);

    expect(wrapper.text()).toContain("CheckoutLatencyHigh");
    expect(wrapper.text()).toContain("案例摘要");
    await wrapper.get("button").trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.path).toBe("/aiops");
  });

  it("renders diagnostic history tasks", async () => {
    const { wrapper } = await mountView(AiopsHistoryView);

    expect(wrapper.text()).toContain("Inspect latency");
  });
});
