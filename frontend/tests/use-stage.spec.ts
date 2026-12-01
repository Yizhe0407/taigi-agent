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

function shown() {
  const value = stage.stage.value
  if (value.mode !== "focus") return value.mode
  return { chips: value.chips.map((chip) => chip.route), focus: value.focus, faded: value.faded }
}

afterEach(() => stage.reset())

function show(display: StageDisplay | null) {
  stage.beginTurn()
  stage.receive(display)
  stage.speak()
}

describe("voice stage", () => {
  it("waits for the first spoken sentence before focusing a turn's bus", () => {
    stage.beginTurn()
    stage.receive(cards("201"))
    expect(shown()).toBe("list")
    stage.speak()
    expect(shown()).toEqual({ chips: ["201"], focus: "201-0", faded: false })
  })

  it("shows a display that arrives after speaking started", () => {
    stage.beginTurn()
    stage.speak()
    stage.receive(cards("201"))
    expect(shown()).toEqual({ chips: ["201"], focus: "201-0", faded: false })
  })

  it("goes back to the list when the next turn shows nothing", () => {
    show(cards("201"))
    stage.beginTurn()
    stage.receive(null)
    expect(stage.stage.value.mode).toBe("focus")
    stage.speak()
    expect(shown()).toBe("list")
  })

  it("keeps the screen when a turn sends no display at all", () => {
    show(cards("201"))
    stage.beginTurn()
    stage.speak()
    expect(shown()).toEqual({ chips: ["201"], focus: "201-0", faded: false })
  })

  it("adds follow-up buses as chips and focuses the newest", () => {
    show(cards("301"))
    show({ ...cards("201"), append: true })
    expect(shown()).toEqual({ chips: ["301", "201"], focus: "201-0", faded: false })
    show({ ...cards("301"), append: true })
    expect(shown()).toEqual({ chips: ["201", "301"], focus: "301-0", faded: false })
  })

  it("leaves the screen alone when a follow-up finds no other bus", () => {
    show(cards("301"))
    show({ ...cards(), append: true })
    expect(shown()).toEqual({ chips: ["301"], focus: "301-0", faded: false })
  })

  it("fades the focus and drops the unspoken display on barge-in", () => {
    show(cards("301"))
    stage.beginTurn()
    stage.receive(cards("202"))
    stage.cancel()
    stage.speak()
    expect(shown()).toEqual({ chips: ["301"], focus: "301-0", faded: true })
  })

  it("replaces the chips on a new question and marks a rescued guess", () => {
    show(cards("301"))
    show({ ...cards("202"), rescued: "斗南" })
    const value = stage.stage.value
    expect(value.mode === "focus" && value.chips.map((chip) => [chip.route, chip.rescued])).toEqual([["202", "斗南"]])
  })

  it("lets the rider switch to another chip", () => {
    show(cards("301", "201"))
    stage.focus("201-0")
    expect(shown()).toEqual({ chips: ["301", "201"], focus: "201-0", faded: false })
    stage.focus("999-0")
    expect(shown()).toEqual({ chips: ["301", "201"], focus: "201-0", faded: false })
  })

  it("highlights rows instead of focusing a route", () => {
    show({ kind: "highlight", cards: [], routes: ["201", "7"], append: false, rescued: null })
    expect(stage.stage.value).toEqual({ mode: "highlight", routes: ["201", "7"] })
  })
})
