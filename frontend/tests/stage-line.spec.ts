import { describe, expect, it } from "vitest"

import type { RouteStopDetail } from "@/features/departures/types"
import { stageLine } from "@/features/departures/utils/stage-line"

const names = ["起站", "斗六國小", "中站", "斗六火車站", "大學路", "後站", "雲科大", "終點"]
const stops: RouteStopDetail[] = names.map((name, i) => ({
  seq: i + 1,
  name,
  isCurrentStop: name === "斗六火車站",
  statusText: "",
  minutes: null,
  scheduledTime: null,
}))

describe("stageLine", () => {
  it("runs from the approaching bus through this stop to the destination", () => {
    const line = stageLine(stops, [{ seq: 2, arriving: false }], "雲科大", true)!
    expect(line.dots.map((dot) => dot.tone)).toEqual(["stop", "stop", "here", "stop", "stop", "dest"])
    expect(line.progress).toBe("前 2 站 · 斗六國小")
    expect(line.span).toBe("本站 → 雲科大 · 3 站")
    expect(line.bus).toBeCloseTo(10)
  })

  it("picks the nearest bus that has not passed this stop", () => {
    const line = stageLine(stops, [{ seq: 1, arriving: true }, { seq: 3, arriving: true }, { seq: 5, arriving: false }], "雲科大", true)!
    expect(line.progress).toBe("前 1 站 · 中站")
  })

  it("says the bus is pulling in when it is at this stop", () => {
    const line = stageLine(stops, [{ seq: 4, arriving: true }], "雲科大", true)!
    expect(line.progress).toBe("進站中")
    expect(line.bus).toBe(0)
  })

  it("separates unknown positions from no bus on the road", () => {
    expect(stageLine(stops, null, "雲科大", true)!.progress).toBe("車輛位置暫時查不到")
    const none = stageLine(stops, [], "雲科大", true)!
    expect(none.progress).toBe("")
    expect(none.bus).toBeNull()
    expect(none.dots[0].tone).toBe("stop")
  })

  it("draws only the road ahead for a route question", () => {
    const line = stageLine(stops, [{ seq: 2, arriving: false }], "雲科大", false)!
    expect(line.dots.map((dot) => dot.tone)).toEqual(["here", "stop", "stop", "dest"])
    expect(line.bus).toBeNull()
  })

  it("runs to the terminal when no destination was asked", () => {
    expect(stageLine(stops, [], null, true)!.span).toBe("往 終點")
  })
})
