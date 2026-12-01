import { afterEach, describe, expect, it } from "vitest"

import { useStage, type StageDisplay } from "@/features/departures/composables/useStage"

const stage = useStage()

function cards(...routes: string[]): StageDisplay {
  return {
    kind: "arrivals",
    cards: routes.map((route) => ({ route, goBack: 0, destination: "斗六火車站" })),
    routes: [],
    append: false,
    rescued: null,
  }
}

function shownRoutes() {
  const value = stage.stage.value
  return value.mode === "cards" ? value.cards.map((card) => [card.route, card.old]) : value.mode
}

afterEach(() => stage.reset())

function show(display: StageDisplay | null) {
  stage.beginTurn()
  stage.receive(display)
  stage.speak()
}

describe("voice stage", () => {
  it("waits for the first spoken sentence before showing a turn's cards", () => {
    stage.beginTurn()
    stage.receive(cards("201"))
    expect(stage.stage.value.mode).toBe("list")
    stage.speak()
    expect(shownRoutes()).toEqual([["201", false]])
  })

  it("shows a display that arrives after speaking started", () => {
    stage.beginTurn()
    stage.speak()
    stage.receive(cards("201"))
    expect(shownRoutes()).toEqual([["201", false]])
  })

  it("goes back to the list when the next turn shows nothing", () => {
    show(cards("201"))
    stage.beginTurn()
    stage.receive(null)
    expect(stage.stage.value.mode).toBe("cards")
    stage.speak()
    expect(stage.stage.value.mode).toBe("list")
  })

  it("keeps the screen when a turn sends no display at all", () => {
    show(cards("201"))
    stage.beginTurn()
    stage.speak()
    expect(shownRoutes()).toEqual([["201", false]])
  })

  it("appends follow-up buses, fades the earlier ones and keeps at most two", () => {
    show(cards("301"))
    show({ ...cards("201"), append: true })
    expect(shownRoutes()).toEqual([["301", true], ["201", false]])
    show({ ...cards("7"), append: true })
    expect(shownRoutes()).toEqual([["201", true], ["7", false]])
  })

  it("leaves the screen alone when a follow-up finds no other bus", () => {
    show(cards("301"))
    show({ ...cards(), append: true })
    expect(shownRoutes()).toEqual([["301", false]])
  })

  it("fades shown cards and drops the unspoken display on barge-in", () => {
    show(cards("301"))
    stage.beginTurn()
    stage.receive(cards("202"))
    stage.cancel()
    expect(shownRoutes()).toEqual([["301", true]])
    stage.speak()
    expect(shownRoutes()).toEqual([["301", true]])
  })

  it("replaces cards on a new question and marks a rescued guess", () => {
    show(cards("301"))
    show({ ...cards("202"), rescued: "斗南" })
    const value = stage.stage.value
    expect(value.mode === "cards" && value.cards.map((card) => [card.route, card.rescued])).toEqual([["202", "斗南"]])
  })

  it("highlights rows instead of showing cards", () => {
    show({ kind: "highlight", cards: [], routes: ["201", "7"], append: false, rescued: null })
    expect(stage.stage.value).toEqual({ mode: "highlight", routes: ["201", "7"] })
  })
})
