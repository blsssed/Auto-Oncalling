// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AiopsDiagnosticSummary } from "@agent-py/api-contracts";
import { useAiopsStore } from "../src/stores/aiops";
import AiopsView from "../src/views/AiopsView.vue";

const task: AiopsDiagnosticSummary = {
  id: "task-1", ownerUserId: "user-1", status: "succeeded", query: "结算接口超时",
  inputPayload: {}, resultPayload: {}, reports: [], createdAt: "2026-07-10T08:00:00Z",
  updatedAt: "2026-07-10T08:00:02Z", completedAt: "2026-07-10T08:00:02Z"
};

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("诊断详情", () => {
  it("初始收起调查与备用报告，点击引用后展开并定位对应的证据", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const aiops = useAiopsStore();
    vi.spyOn(aiops, "initialize").mockResolvedValue();
    vi.spyOn(aiops, "subscribeActiveAlerts").mockImplementation(() => undefined);
    aiops.activeDiagnosticId = task.id;
    aiops.activeTask = task;
    aiops.evidenceChain = {
      task, steps: [], toolCalls: [], reportEvidenceLinks: [], checkpoints: [],
      evidence: [{
        id: "log-1", taskId: task.id, kind: "log", source: "SearchLog",
        summary: "支付超时", stepId: null, toolCallId: null, payload: {}, createdAt: task.createdAt
      }],
      reports: [{
        id: "report-1", title: "延迟报告", content: "备用 Markdown", payload: {},
        evidenceIds: ["log-1"], createdAt: task.createdAt,
        diagnosis: {
          version: 1, assessment: "supported", summary: "支付超时",
          hypotheses: [{
            id: "h1", title: "下游调用超时",
            supportingEvidence: [{ evidenceId: "log-1", excerpt: "支付超时" }], opposingEvidence: []
          }],
          missingInformation: [], recommendations: [], verificationSteps: []
        }
      }]
    };
    const wrapper = mount(AiopsView, {
      attachTo: document.body,
      global: { plugins: [pinia], stubs: { UserFeedbackControl: true, RouterLink: true } }
    });
    expect(wrapper.get(".aiops-report").text()).toContain("延迟报告");
    expect(wrapper.get("#manual-diagnosis").isVisible()).toBe(false);
    expect(wrapper.find(".aiops-execution, .aiops-timeline, .markdown-content").exists()).toBe(false);

    const scroll = vi.fn();
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scroll });
    try {
      await wrapper.get(".diagnosis button").trigger("click");
      await flushPromises();
      expect(wrapper.get(".investigation-process").attributes("open")).toBeDefined();
      const evidence = wrapper.get("#evidence-log-1");
      expect(evidence.attributes("open")).toBeDefined();
      expect(document.activeElement).toBe(evidence.element);
      expect(scroll).toHaveBeenCalled();
      await wrapper.get("button[aria-controls='manual-diagnosis']").trigger("click");
      expect(wrapper.get("#manual-diagnosis").isVisible()).toBe(true);
    } finally {
      Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
      wrapper.unmount();
    }
  });
});
