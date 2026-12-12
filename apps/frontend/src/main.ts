import { createApp } from "vue";
import { createPinia } from "pinia";

import App from "./App.vue";
import { onSessionInvalidated } from "./authSession";
import { createAppRouter } from "./router";
import { createAuthRouteAccess, useAuthStore } from "./stores/auth";
import { useFeedbackStore } from "./stores/feedback";
import { applyInitialTheme, useThemeStore } from "./stores/theme";
import "./styles.css";

applyInitialTheme();

const app = createApp(App);
const pinia = createPinia();
app.use(pinia);
useThemeStore(pinia).initialize();
const authStore = useAuthStore(pinia);
const router = createAppRouter(createAuthRouteAccess(authStore));
onSessionInvalidated(() => {
  // 传输层只发信号：这里统一清理 token/业务 store 并回到登录页。
  authStore.clearSession();
  useFeedbackStore(pinia).showError("登录已过期，请重新登录。");
  if (router.currentRoute.value.path !== "/login") {
    void router.push({ path: "/login" });
  }
});
app.use(router);
app.mount("#app");
