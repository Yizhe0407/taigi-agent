import { readonly, ref } from "vue"

export type StageCard = {
  route: string
  goBack: number
  destination: string | null
}

/** What the backend tool chose to show beside its answer (`display` event). */
export type StageDisplay = {
  kind: "arrivals" | "route" | "highlight"
  cards: StageCard[]
  routes: string[]
  append: boolean
  rescued: string | null
}

export type StageChip = StageCard & {
  key: string
  kind: "arrivals" | "route"
  rescued: string | null
}

export type Stage =
  | { mode: "list" }
  /** One route drawn in full; the other buses of the conversation wait as chips. */
  | { mode: "focus"; chips: StageChip[]; focus: string; faded: boolean }
  | { mode: "highlight"; routes: string[] }

const stage = ref<Stage>({ mode: "list" })
// undefined: nothing waiting. null: this turn showed nothing, so go back to the list.
let pending: StageDisplay | null | undefined
let speaking = false

function apply(display: StageDisplay | null): void {
  if (display === null) {
    stage.value = { mode: "list" }
    return
  }
  if (display.kind === "highlight") {
    stage.value = { mode: "highlight", routes: display.routes }
    return
  }
  const kind = display.kind
  const fresh = display.cards.map((card) => ({
    ...card,
    key: `${card.route}-${card.goBack}`,
    kind,
    rescued: display.rescued,
  }))
  if (!fresh.length) {
    // An empty follow-up means "no other bus": what is shown stays.
    if (!display.append) stage.value = { mode: "list" }
    return
  }
  const kept =
    display.append && stage.value.mode === "focus"
      ? stage.value.chips.filter((chip) => !fresh.some((card) => card.key === chip.key))
      : []
  stage.value = { mode: "focus", chips: [...kept, ...fresh], focus: fresh[0].key, faded: false }
}

function flush(): void {
  if (pending === undefined) return
  const display = pending
  pending = undefined
  apply(display)
}

export function useStage() {
  return {
    stage: readonly(stage),
    /** A new spoken turn starts; its display arrives later. */
    beginTurn(): void {
      pending = undefined
      speaking = false
    },
    /** Hold the turn's display until its first sentence plays. */
    receive(display: StageDisplay | null): void {
      pending = display
      if (speaking) flush()
    },
    /** Typed chat has no playback to wait for. */
    showNow(display: StageDisplay | null): void {
      pending = undefined
      apply(display)
    },
    /** The turn's first sentence started playing. */
    speak(): void {
      speaking = true
      flush()
    },
    /** Barge-in: what is on screen stays but fades; the unspoken display is dropped. */
    cancel(): void {
      pending = undefined
      speaking = false
      if (stage.value.mode === "focus") stage.value = { ...stage.value, faded: true }
    },
    /** The rider tapped another bus's chip. */
    focus(key: string): void {
      if (stage.value.mode === "focus" && stage.value.chips.some((chip) => chip.key === key)) {
        stage.value = { ...stage.value, focus: key }
      }
    },
    showList(): void {
      stage.value = { mode: "list" }
    },
    reset(): void {
      pending = undefined
      speaking = false
      stage.value = { mode: "list" }
    },
  }
}
