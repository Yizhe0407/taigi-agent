<script setup lang="ts">
import { List } from "@lucide/vue"
import { computed } from "vue"

import type { RouteColorToken } from "@/lib/route-colors"

import { useStage, type StageChip } from "../composables/useStage"
import type { DepartureRouteStatus } from "../types"
import { departureMinutesLabel, splitDirectionLabel } from "../utils/departure-status"
import RouteList from "./RouteList.vue"
import StageFocus from "./StageFocus.vue"

const props = defineProps<{
  routes: DepartureRouteStatus[]
  nextBest: DepartureRouteStatus | null
  isLoading: boolean
  routeColors: Record<string, RouteColorToken>
  dataUpdatedAt?: number
  refreshIntervalMs?: number
}>()

const emit = defineEmits<{
  select: [route: DepartureRouteStatus]
}>()

const { stage, showList, focus } = useStage()

const focused = computed(() => (stage.value.mode === "focus" ? stage.value : null))
const current = computed(() => focused.value?.chips.find((chip) => chip.key === focused.value?.focus) ?? null)
const highlight = computed(() => (stage.value.mode === "highlight" ? stage.value.routes : undefined))

const title = computed(() => {
  const chip = current.value
  if (!chip) return ""
  if (chip.destination) return chip.kind === "route" ? `${chip.route} 到 ${chip.destination}` : `去 ${chip.destination}`
  return chip.kind === "route" ? `${chip.route} 路線` : `${chip.route} 到本站`
})

const nextHeading = computed(() => splitDirectionLabel(props.nextBest?.direction ?? ""))

function statusOf(chip: StageChip): DepartureRouteStatus | null {
  return props.routes.find((route) => route.route === chip.route && route.goBack === chip.goBack) ?? null
}

function chipLabel(chip: StageChip): string {
  const status = statusOf(chip)
  if (chip.kind === "route" || !status) return splitDirectionLabel(status?.direction ?? "").destination
  return departureMinutesLabel(status)
}

const NO_COLOR = { bgClass: "bg-kiosk-muted", borderClass: "border-kiosk-muted", textClass: "text-kiosk-muted" }

function toneOf(route: string) {
  return props.routeColors[route] ?? NO_COLOR
}

function colorOf(route: string): string {
  return toneOf(route).bgClass
}

function select(chip: StageChip): void {
  const status = statusOf(chip)
  if (status) emit("select", status)
}
</script>

<template>
  <div class="w-full h-full flex flex-col min-h-0 gap-3">
    <div
      v-if="nextBest"
      class="stage-strip shrink-0 flex items-center justify-between gap-3 px-4 py-2.5 rounded-[18px] bg-kiosk-soft border-2 border-kiosk-line"
    >
      <span class="flex items-baseline gap-2 min-w-0">
        <span class="text-base font-bold text-kiosk-muted shrink-0">下一班</span>
        <span class="text-xl font-extrabold text-kiosk-ink tabular-nums">{{ nextBest.route }}</span>
        <span class="text-base text-kiosk-ink font-bold truncate">{{ nextHeading.prefix }}{{ nextHeading.destination }}</span>
      </span>
      <span class="text-lg font-bold text-kiosk-accent tabular-nums shrink-0">{{ departureMinutesLabel(nextBest) }}</span>
    </div>

    <div class="relative flex-1 min-h-0 flex flex-col">
      <Transition name="stage-swap" mode="out-in">
        <div v-if="focused && current" key="focus" class="flex-1 min-h-0 flex flex-col gap-3">
          <div class="flex justify-between items-center gap-3 pb-3 border-b-2 border-kiosk-line shrink-0">
            <div v-if="focused.chips.length > 1" class="flex flex-wrap gap-2 min-w-0">
              <button
                v-for="chip in focused.chips"
                :key="chip.key"
                class="h-11 pl-1.5 pr-4 rounded-full border-2 font-[inherit] cursor-pointer inline-flex items-center gap-2 transition-colors duration-200"
                :class="chip.key === focused.focus ? 'bg-kiosk-accent-soft border-kiosk-accent' : 'bg-white border-kiosk-line'"
                @click="focus(chip.key)"
              >
                <span
                  class="w-8 h-8 rounded-full text-white text-sm font-extrabold tabular-nums inline-flex items-center justify-center"
                  :class="colorOf(chip.route)"
                >{{ chip.route }}</span>
                <span class="text-base font-bold text-kiosk-ink tabular-nums">{{ chipLabel(chip) }}</span>
              </button>
            </div>
            <div v-else class="min-w-0 px-3 text-2xl font-bold text-kiosk-ink truncate">{{ title }}</div>
            <button
              class="h-10 px-4 bg-kiosk-soft border-2 border-kiosk-line rounded-full text-[15px] font-bold text-kiosk-ink font-[inherit] cursor-pointer inline-flex items-center gap-2 shrink-0"
              @click="showList"
            >
              <List class="size-5" :stroke-width="2.2" />
              回到列表
            </button>
          </div>
          <Transition name="stage-focus" mode="out-in" appear>
            <StageFocus
              :key="current.key"
              :chip="current"
              :status="statusOf(current)"
              :color="toneOf(current.route)"
              :faded="focused.faded"
              @select="select(current)"
            />
          </Transition>
        </div>
        <div v-else key="list" class="flex-1 min-h-0 flex flex-col">
          <RouteList
            :routes="routes"
            :is-loading="isLoading"
            :route-colors="routeColors"
            :data-updated-at="dataUpdatedAt"
            :refresh-interval-ms="refreshIntervalMs"
            :highlight="highlight"
            stagger
            @select="emit('select', $event)"
          />
        </div>
      </Transition>
    </div>
  </div>
</template>

<style scoped>
.stage-strip {
  animation: stage-unfold 400ms ease-out 200ms both;
}
@keyframes stage-unfold {
  from {
    opacity: 0;
    transform: translateY(-8px);
  }
}
.stage-swap-leave-active {
  transition: opacity 250ms ease-in, transform 250ms ease-in;
}
.stage-swap-leave-to {
  opacity: 0;
  transform: translateX(-40px);
}
.stage-focus-enter-active {
  transition: opacity 400ms ease-out, transform 400ms ease-out;
}
.stage-focus-enter-from {
  opacity: 0;
  transform: translateX(60px);
}
.stage-focus-leave-active {
  transition: opacity 200ms ease-in, transform 200ms ease-in;
}
.stage-focus-leave-to {
  opacity: 0;
  transform: translateX(-30px);
}
@media (prefers-reduced-motion: reduce) {
  .stage-strip {
    animation: none;
  }
  .stage-swap-leave-active,
  .stage-focus-enter-active,
  .stage-focus-leave-active {
    transition-duration: 1ms;
  }
}
</style>
