import {
  createMemoryHistory,
  createRouter,
  createWebHistory,
  type Router
} from "vue-router";

import AiopsWorkspaceLayout from "../layouts/AiopsWorkspaceLayout.vue";
import WorkspaceLayout from "../layouts/WorkspaceLayout.vue";
import AuthView from "../views/AuthView.vue";
import AiopsView from "../views/AiopsView.vue";

export interface AuthRouteAccess {
  initialize(): Promise<void>;
  isAuthenticated(): boolean;
}

export function createAppRouter(auth: AuthRouteAccess): Router {
  const router = createRouter({
    history: typeof window === "undefined" ? createMemoryHistory() : createWebHistory(),
    routes: [
      { path: "/demo", name: "demo", component: () => import("../views/DemoView.vue"), meta: { offlineDemo: true } },
      { path: "/", redirect: "/aiops" },
      {
        path: "/login",
        name: "login",
        component: AuthView,
        props: { mode: "login" },
        meta: { publicOnly: true }
      },
      {
        path: "/register",
        name: "register",
        component: AuthView,
        props: { mode: "register" },
        meta: { publicOnly: true }
      },
      {
        path: "/",
        component: WorkspaceLayout,
        meta: { requiresAuth: true },
        children: [
          {
            path: "chat",
            name: "chat",
            component: () => import("../views/ChatView.vue"),
            meta: { title: "对话" }
          },
          {
            path: "knowledge",
            name: "knowledge",
            component: () => import("../views/KnowledgeView.vue"),
            meta: { title: "知识库" }
          },
          {
            path: "aiops",
            component: AiopsWorkspaceLayout,
            meta: { title: "AI 运维中心" },
            children: [
              {
                path: "",
                name: "aiops",
                component: AiopsView,
                meta: { title: "诊断台" }
              },
              {
                path: "overview",
                name: "aiops-overview",
                component: () => import("../views/AiopsOverviewView.vue"),
                meta: { title: "总览" }
              },
              {
                path: "alerts",
                name: "aiops-alerts",
                component: () => import("../views/AiopsAlertsView.vue"),
                meta: { title: "告警中心" }
              },
              {
                path: "cases",
                name: "aiops-cases",
                component: () => import("../views/AiopsCasesView.vue"),
                meta: { title: "案例库" }
              },
              {
                path: "history",
                name: "aiops-history",
                component: () => import("../views/AiopsHistoryView.vue"),
                meta: { title: "历史记录" }
              }
            ]
          },
          {
            path: "monitor/metrics",
            name: "monitor-metrics",
            component: () => import("../views/MetricsExplorerView.vue"),
            meta: { title: "Prometheus 指标监控" }
          },
          {
            path: "monitor/sources",
            name: "monitor-sources",
            component: () => import("../views/PrometheusSourcesView.vue"),
            meta: { title: "数据源管理" }
          },
          {
            path: "mcp",
            name: "mcp",
            component: () => import("../views/McpView.vue"),
            meta: { title: "工具连接（MCP）" }
          },
          {
            path: "profile",
            component: () => import("../views/ProfileView.vue"),
            redirect: "/profile/model",
            children: [
              {
                path: "model",
                name: "profile-model",
                component: () => import("../views/ModelConfigView.vue"),
                meta: { title: "模型配置" }
              },
              {
                path: "info",
                name: "profile-info",
                component: () => import("../views/PersonalInfoView.vue"),
                meta: { title: "个人信息" }
              },
              {
                path: "about",
                name: "profile-about",
                component: () => import("../views/ProfileAboutView.vue"),
                meta: { title: "关于" }
              }
            ]
          }
        ]
      },
      { path: "/:pathMatch(.*)*", redirect: "/aiops" }
    ]
  });

  let initialization: Promise<void> | null = null;
  router.beforeEach(async (to) => {
    if (to.meta.offlineDemo === true) return true;
    initialization ??= auth.initialize();
    await initialization;
    const requiresAuth = to.matched.some((record) => record.meta.requiresAuth === true);
    const publicOnly = to.matched.some((record) => record.meta.publicOnly === true);
    if (requiresAuth && !auth.isAuthenticated()) {
      return { path: "/login", query: { redirect: to.fullPath } };
    }
    if (publicOnly && auth.isAuthenticated()) {
      return { path: "/aiops" };
    }
    return true;
  });

  return router;
}
