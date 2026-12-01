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

export type ShownCard = StageCard & {
  key: string
  kind: "arrivals" | "route"
  rescued: string | null
  old: boolean
}

export type Stage =
  | { mode: "list" }
  | { mode: "cards"; cards: ShownCard[] }
  | { mode: "highlight"; routes: string[] }

// Two cards fit the right column; a third pushes the oldest out.
const MAX_CARDS = 2

const stage = ref<Stage>({ mode: "list" })
// undefined: nothing waiting. null: this turn showed nothing, so go back to the list.
let pending: StageDisplay | null | undefined
let speaking = false
let cardSeq = 0

function dimCards(): void {
  if (stage.value.mode !== "cards") return
  stage.value = { mode: "cards", cards: stage.value.cards.map((card) => ({ ...card, old: true })) }
}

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
    key: `${card.route}-${card.goBack}-${++cardSeq}`,
    kind,
    rescued: display.rescued,
    old: false,
  }))
  if (!display.append || stage.value.mode !== "cards") {
    if (fresh.length) stage.value = { mode: "cards", cards: fresh }
    else if (!display.append) stage.value = { mode: "list" }
    return
  }
  if (!fresh.length) return
  const kept = stage.value.cards.map((card) => ({ ...card, old: true }))
  stage.value = { mode: "cards", cards: [...kept, ...fresh].slice(-MAX_CARDS) }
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
      dimCards()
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
