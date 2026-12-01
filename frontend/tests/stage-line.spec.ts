import { describe, expect, it } from "vitest"

import type { RouteStopDetail } from "@/features/departures/types"
import { stageLine, type StageRow } from "@/features/departures/utils/stage-line"

const names = ["起站", "斗六國小", "中站", "斗六火車站", "大學路", "後站", "雲科大", "終點"]
const stops: RouteStopDetail[] = names.map((name, i) => ({
  seq: i + 1,
  name,
  isCurrentStop: name === "斗六火車站",
  statusText: "",
  minutes: null,
  scheduledTime: null,
}))

function text(rows: StageRow[]): string[] {
  return rows.map((row) => (row.kind === "gap" ? `⋮${row.count}` : row.tone === "stop" ? row.name : `${row.name}:${row.tone}`))
}

describe("stageLine", () => {
  it("names every stop from the approaching bus through this stop to the destination", () => {
    const line = stageLine(stops, [{ seq: 2, arriving: false }], "雲科大", true, 10)!
    expect(text(line.rows)).toEqual(["斗六國小", "中站", "斗六火車站:here", "大學路", "後站", "雲科大:dest"])
    expect(line.bus).toBe(0.5)
    expect(line.progress).toBe("公車在前 2 站")
    expect(line.onward).toBe("繼續開往 終點")
    expect(line.span).toBe("本站 → 雲科大 · 3 站")
  })

  it("folds the stops farthest from this stop when the column is short", () => {
    const line = stageLine(stops, [{ seq: 1, arriving: true }], "終點", true, 7)!
    expect(text(line.rows)).toEqual(["起站", "斗六國小", "中站", "斗六火車站:here", "大學路", "⋮2", "終點:dest"])
    const short = stageLine(stops, [{ seq: 1, arriving: true }], "終點", true, 5)!
    expect(text(short.rows)).toEqual(["起站", "⋮2", "斗六火車站:here", "⋮3", "終點:dest"])
    expect(line.bus).toBe(0)
    expect(line.onward).toBeNull()
  })

  it("picks the nearest bus that has not passed this stop", () => {
    const line = stageLine(stops, [{ seq: 1, arriving: true }, { seq: 3, arriving: true }, { seq: 5, arriving: false }], "雲科大", true, 10)!
    expect(line.progress).toBe("公車在前 1 站")
    expect(text(line.rows)[0]).toBe("中站")
  })

  it("says the bus is pulling in when it is at this stop", () => {
    const line = stageLine(stops, [{ seq: 4, arriving: true }], "雲科大", true, 10)!
    expect(line.progress).toBe("進站中")
    expect(line.bus).toBe(0)
    expect(text(line.rows)[0]).toBe("斗六火車站:here")
  })

  it("separates unknown positions from no bus on the road", () => {
    expect(stageLine(stops, null, "雲科大", true, 10)!.progress).toBe("車輛位置暫時查不到")
    const none = stageLine(stops, [], "雲科大", true, 10)!
    expect(none.progress).toBe("")
    expect(none.bus).toBeNull()
    expect(text(none.rows)[0]).toBe("斗六火車站:here")
  })

  it("draws only the road ahead for a route question", () => {
    const line = stageLine(stops, [{ seq: 2, arriving: false }], "雲科大", false, 10)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲科大:dest"])
    expect(line.bus).toBeNull()
  })

  it("never draws the terminal as a stop when no destination was asked", () => {
    const line = stageLine(stops, [], null, true, 10)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲科大"])
    expect(line.onward).toBe("開往 終點")
    expect(line.span).toBeNull()
  })
})
