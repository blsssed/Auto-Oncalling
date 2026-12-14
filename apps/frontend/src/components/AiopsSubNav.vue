<script setup lang="ts">
import { Activity, BellRing, FolderOpen, History, LayoutDashboard } from "lucide-vue-next";
import { computed, ref, watch } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const props = defineProps<{ readonly duty?: boolean }>();
const more = ref<HTMLDetailsElement | null>(null);

const entries = [
  { label: "总览", icon: LayoutDashboard, to: "/aiops/overview" },
  { label: "诊断", icon: Activity, to: "/aiops" },
  { label: "告警", icon: BellRing, to: "/aiops/alerts" },
  { label: "案例", icon: FolderOpen, to: "/aiops/cases" },
  { label: "历史", icon: History, to: "/aiops/history" }
] as const;

const activePath = computed(() => route.path);
const [overview, diagnosis, alerts, cases, history] = entries;
const primary = computed(() => props.duty ? [alerts, diagnosis, history] : entries);
const secondary = [overview, cases];
const activeSecondary = computed(() => secondary.find(entry => entry.to === activePath.value));

function closeMore(): void {
  if (more.value?.open) more.value.open = false;
}
watch(activePath, closeMore);
</script>

<template>
  <nav class="aiops-sub-nav" :aria-label="duty ? '值班台导航' : 'AI 运维中心导航'">
    <RouterLink
      v-for="entry in primary"
      :key="entry.to"
      :to="entry.to"
      class="aiops-sub-nav__link"
      :class="{ 'aiops-sub-nav__link--active': activePath === entry.to }"
      :aria-current="activePath === entry.to ? 'page' : undefined"
    >
      <component :is="entry.icon" :size="15" stroke-width="1.8" aria-hidden="true" />
      {{ entry.label }}
    </RouterLink>
    <details
      v-if="duty"
      ref="more"
      @keydown.esc="closeMore(); more?.querySelector('summary')?.focus()"
      @focusout="!more?.contains($event.relatedTarget as Node | null) && closeMore()"
    >
      <summary :class="{ 'aiops-sub-nav__link--active': activeSecondary }">{{ activeSecondary?.label ?? "更多" }}</summary>
      <div class="aiops-sub-nav__menu">
        <RouterLink
          v-for="entry in secondary"
          :key="entry.to"
          :to="entry.to"
          :aria-current="activePath === entry.to ? 'page' : undefined"
          @click="closeMore"
        >{{ entry.label }}</RouterLink>
      </div>
    </details>
  </nav>
</template>

<style scoped>
.aiops-sub-nav { align-items: stretch; background: var(--surface-raised); border-bottom: 1px solid var(--line); display: flex; gap: 1.35rem; padding: 0 clamp(0.9rem, 2.4vw, 1.6rem); scrollbar-width: none; }
.aiops-sub-nav::-webkit-scrollbar { display: none; }
.aiops-sub-nav__link { align-items: center; color: var(--text-secondary); display: inline-flex; flex: none; font-size: 0.8rem; font-weight: 500; gap: 0.38rem; min-height: 2.5rem; padding: 0 0.1rem; position: relative; text-decoration: none; transition: color var(--transition-fast); white-space: nowrap; }
.aiops-sub-nav__link:hover { color: var(--text-primary); }
.aiops-sub-nav__link--active { color: var(--text-primary); font-weight: 600; }
.aiops-sub-nav__link--active::after { background: var(--accent-solid); border-radius: 2px 2px 0 0; bottom: 0; content: ""; height: 2px; left: 0; position: absolute; right: 0; }
details { color: var(--text-secondary); position: relative; }
summary { cursor: pointer; font-size: 0.8rem; line-height: 2.5rem; position: relative; text-align: center; }
.aiops-sub-nav__menu { background: var(--surface-raised); border: 1px solid var(--line-strong); border-radius: var(--radius-sm); min-width: 7rem; position: absolute; right: 0; top: 100%; z-index: 5; }
.aiops-sub-nav__menu a { display: block; padding: 0.8rem 1rem; text-decoration: none; }
.aiops-sub-nav__menu a:is(:hover, [aria-current]) { background: var(--accent-soft); color: var(--accent-strong); }
@media (max-width: 520px) {
  .aiops-sub-nav { gap: 0; padding: 0; }
  .aiops-sub-nav__link, details { flex: 1; font-size: 0.84rem; justify-content: center; min-height: 2.75rem; }
  summary { font-size: 0.84rem; line-height: 2.75rem; }
  .aiops-sub-nav__link svg { display: none; }
}
</style>
