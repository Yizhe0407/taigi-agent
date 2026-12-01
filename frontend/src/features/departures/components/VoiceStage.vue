<script setup lang="ts">
import { List } from "@lucide/vue"
import { computed } from "vue"

import type { RouteColorToken } from "@/lib/route-colors"

import { useStage, type ShownCard } from "../composables/useStage"
import type { DepartureRouteStatus } from "../types"
import { departureMinutesLabel, splitDirectionLabel } from "../utils/departure-status"
import RouteList from "./RouteList.vue"
import StageRouteCard from "./StageRouteCard.vue"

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

const { stage, showList } = useStage()

const cards = computed(() => (stage.value.mode === "cards" ? stage.value.cards : []))
const highlight = computed(() => (stage.value.mode === "highlight" ? stage.value.routes : undefined))

const title = computed(() => {
  const card = [...cards.value].reverse().find((c) => !c.old) ?? cards.value[cards.value.length - 1]
  if (!card) return ""
  if (card.destination) return card.kind === "route" ? `${card.route} 到 ${card.destination}` : `去 ${card.destination}`
  return card.kind === "route" ? `${card.route} 路線` : `${card.route} 到本站`
})

const nextHeading = computed(() => splitDirectionLabel(props.nextBest?.direction ?? ""))

function statusOf(card: ShownCard): DepartureRouteStatus | null {
  return props.routes.find((route) => route.route === card.route && route.goBack === card.goBack) ?? null
}

function colorOf(route: string): string {
  return props.routeColors[route]?.bgClass ?? "bg-kiosk-muted"
}

function select(card: ShownCard): void {
  const status = statusOf(card)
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
        <div v-if="cards.length" key="cards" class="flex-1 min-h-0 flex flex-col gap-3">
          <div class="flex justify-between items-center gap-3 px-3 pb-3 border-b-2 border-kiosk-line shrink-0">
            <div class="min-w-0 text-2xl font-bold text-kiosk-ink truncate">{{ title }}</div>
            <button
              class="h-10 px-4 bg-kiosk-soft border-2 border-kiosk-line rounded-full text-[15px] font-bold text-kiosk-ink font-[inherit] cursor-pointer inline-flex items-center gap-2 shrink-0"
              @click="showList"
            >
              <List class="size-5" :stroke-width="2.2" />
              回到列表
            </button>
          </div>
          <TransitionGroup name="stage-card" tag="div" class="relative flex flex-col gap-3" appear>
            <StageRouteCard
              v-for="card in cards"
              :key="card.key"
              :card="card"
              :status="statusOf(card)"
              :color-class="colorOf(card.route)"
              @select="select(card)"
            />
          </TransitionGroup>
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
.stage-card-enter-active {
  transition: opacity 450ms ease-out, transform 450ms ease-out;
}
.stage-card-enter-from {
  opacity: 0;
  transform: translateX(60px);
}
.stage-card-leave-active {
  position: absolute;
  inset-inline: 0;
  transition: opacity 350ms ease-in, transform 350ms ease-in;
}
.stage-card-leave-to {
  opacity: 0;
  transform: translateY(-30px);
}
.stage-card-move {
  transition: transform 400ms ease-out;
}
@media (prefers-reduced-motion: reduce) {
  .stage-strip {
    animation: none;
  }
  .stage-swap-leave-active,
  .stage-card-enter-active,
  .stage-card-leave-active,
  .stage-card-move {
    transition-duration: 1ms;
  }
}
</style>
