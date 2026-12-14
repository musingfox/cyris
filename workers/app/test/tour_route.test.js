// The tour pointer's geometry (src/cyris/entrypoints/static/tour_route.js; UI spec §4 tour pointer):
// the line from the coach to a glow runs only horizontally and vertically, turns in quarter circles,
// leaves the coach outward, ends on the glow's edge, and on a phone climbs the window's left margin.
// The layouts are the tour's own at 1440x900 and 390x844, the boxes as tour.js measures them.
import { describe, it, expect } from "vitest";
import { BEND, DOT_R, GAP, REACH, endBox, glowBox, overlaps, pathOf, route } from "../../../src/cyris/entrypoints/static/tour_route.js";

// The coach bottom right in its column (tour.css: --s-4 from the edges, min(400px, 38vw) wide).
const DESK_COACH = { left: 1056, top: 584, right: 1424, bottom: 884 };
// The phone's sheet: --s-2 from the sides, over the layer dock, its corners --r-step-sm.
const PHONE_COACH = { left: 8, top: 500, right: 382, bottom: 780, radius: 20 };
// Where a phone's page content starts, from the window's left edge (the container's padding).
const PHONE_COLUMN = 16;

const box = (left, top, right, bottom) => ({ left, top, right, bottom });
// Each target's box, the line ending on the box REACH outside it as tour.js routes it. A phone's
// title starts inside its card's padding, as the Features card draws it.
const LAYOUTS = {
  "a title level with the coach, left of it": [DESK_COACH, endBox(box(200, 640, 700, 668))],
  "a title above and left of the coach": [DESK_COACH, endBox(box(200, 300, 700, 352))],
  "a control just left of the coach, under its top": [DESK_COACH, endBox(box(970, 850, 1010, 884))],
  "a target in the coach's column, above it": [DESK_COACH, endBox(box(1100, 120, 1300, 150))],
  "a target right of a coach on the left": [box(16, 584, 384, 884), endBox(box(800, 200, 1100, 240))],
  "a phone's title above the sheet": [PHONE_COACH, endBox(box(41, 210, 349, 262))],
  "a phone's control above the sheet": [PHONE_COACH, endBox(box(300, 90, 344, 124))],
  // The settings page's Copy, at the page's own edge: no room in the margin for a turn.
  "a phone's control at the page's edge": [PHONE_COACH, endBox(box(PHONE_COLUMN, 300, 96, 346))],
  // Entered by its top or bottom edge (`via`), past what sits beside it on its line.
  "a vote's ↑ level with the coach, its ↓ beside it, from below": [DESK_COACH, endBox(box(60, 660, 92, 692)), "below"],
  "a Briefs title above the coach, its votes on its line, from above": [DESK_COACH, endBox(box(90, 223, 440, 245)), "above"],
};
// What sits beside each of those on its line, which the line must not cross: the ↓ and the row's votes.
const BESIDE = {
  "a vote's ↑ level with the coach, its ↓ beside it, from below": glowBox(box(108, 660, 140, 692)),
  "a Briefs title above the coach, its votes on its line, from above": glowBox(box(940, 221, 1000, 247)),
};
// Beside the coach and above it: the line climbs the coach's column, which holds no text.
const ABOVE_BESIDE = new Set(["a title above and left of the coach", "a target right of a coach on the left"]);
const PHONE = new Set(["a phone's title above the sheet", "a phone's control above the sheet", "a phone's control at the page's edge"]);
// Ends beside the target, level with its middle, in its light rather than on the light's edge.
const BESIDE_EDGE = new Set(["a phone's control at the page's edge"]);

const NEAR = 0.01;
const near = (a, b, by = NEAR) => Math.abs(a - b) <= by;
const runs = (points) => points.slice(1).map((p, i) => [points[i], p]);
const inside = (p, b) => p.x > b.left + NEAR && p.x < b.right - NEAR && p.y > b.top + NEAR && p.y < b.bottom - NEAR;
const onEdge = (p, b) =>
  ((near(p.x, b.left) || near(p.x, b.right)) && p.y >= b.top - NEAR && p.y <= b.bottom + NEAR) ||
  ((near(p.y, b.top) || near(p.y, b.bottom)) && p.x >= b.left - NEAR && p.x <= b.right + NEAR);

// The path's commands, each with its numbers.
const commands = (d) => [...d.matchAll(/([MLA])([^MLA]*)/g)].map(([, c, args]) => [c, args.trim().split(/[\s,]+/).map(Number)]);

describe("route", () => {
  for (const [name, [coach, glow, via]] of Object.entries(LAYOUTS)) {
    describe(name, () => {
      const points = route(coach, glow, BEND, via);

      it("is a route", () => {
        expect(points?.length).toBeGreaterThanOrEqual(2);
      });

      it("runs only horizontally or vertically", () => {
        for (const [a, b] of runs(points)) expect(near(a.x, b.x) || near(a.y, b.y)).toBe(true);
      });

      if (BESIDE_EDGE.has(name)) {
        it("ends beside the target, level with its middle, clear of it by more than the glow's gap", () => {
          const end = points.at(-1);
          const target = { left: glow.left + REACH, top: glow.top + REACH, right: glow.right - REACH, bottom: glow.bottom - REACH };
          expect(near(end.y, (target.top + target.bottom) / 2)).toBe(true);
          expect(target.left - end.x).toBeGreaterThan(GAP);
          expect(inside(end, glow)).toBe(true);
          expect(points).toHaveLength(2);
        });
      } else {
        it("ends on the edge of the box it is routed to", () => {
          expect(onEdge(points.at(-1), glow)).toBe(true);
        });
      }

      it("leaves the coach from its edge, outward, and never crosses back over it", () => {
        expect(onEdge(points[0], coach)).toBe(true);
        expect(inside(points[1], coach)).toBe(false);
        expect(onEdge(points[1], coach) && near(points[1].x, points[0].x) && near(points[1].y, points[0].y)).toBe(false);
        // Every run after the first point keeps out of the card: no point inside it, and no run
        // through it.
        for (const [a, b] of runs(points)) {
          const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
          expect(inside(mid, coach)).toBe(false);
          expect(inside(b, coach)).toBe(false);
        }
      });

      it("turns only in full quarter circles of the bend's radius", () => {
        let at = null;
        let arcs = 0;
        for (const [command, n] of commands(pathOf(points))) {
          if (command === "A") {
            const [rx, ry, rotation, large, sweep, x, y] = n;
            expect(rx).toBe(ry);
            expect(rx).toBe(BEND);
            expect([rotation, large]).toEqual([0, 0]);
            expect([0, 1]).toContain(sweep);
            // A quarter turn: the radius along one axis, then along the other.
            expect(near(Math.abs(x - at.x), rx) && near(Math.abs(y - at.y), rx)).toBe(true);
            arcs++;
            at = { x, y };
          } else {
            // A straight run is horizontal or vertical.
            if (command === "L") expect(near(n[0], at.x) || near(n[1], at.y)).toBe(true);
            at = { x: n[0], y: n[1] };
          }
        }
        expect(arcs).toBe(points.length - 2);
        // The path ends where the route does.
        expect(near(at.x, points.at(-1).x) && near(at.y, points.at(-1).y)).toBe(true);
      });

      if (ABOVE_BESIDE.has(name)) {
        it("climbs the coach's own column, then crosses beside the target's line", () => {
          const vertical = runs(points).filter(([a, b]) => near(a.x, b.x) && Math.abs(a.y - b.y) > 1);
          for (const [a] of vertical) expect(a.x >= coach.left - NEAR && a.x <= coach.right + NEAR).toBe(true);
          const [, last] = runs(points).at(-1);
          expect(near(last.y, (glow.top + glow.bottom) / 2)).toBe(true);
        });
      }

      if (via) {
        it(`comes into the target's ${via === "below" ? "bottom" : "top"} edge, crossing nothing beside it`, () => {
          const [a, b] = runs(points).at(-1);
          expect(near(a.x, b.x)).toBe(true);
          expect(near(b.y, via === "below" ? glow.bottom : glow.top)).toBe(true);
          for (const [p, q] of runs(points)) {
            const run = { left: Math.min(p.x, q.x) - 1, right: Math.max(p.x, q.x) + 1, top: Math.min(p.y, q.y) - 1, bottom: Math.max(p.y, q.y) + 1 };
            expect(overlaps(run, BESIDE[name])).toBe(false);
          }
        });
      }

      if (PHONE.has(name)) {
        it("climbs the window's left margin, left of the page's content", () => {
          const vertical = runs(points).filter(([a, b]) => near(a.x, b.x) && Math.abs(a.y - b.y) > 1);
          expect(vertical.length).toBeGreaterThan(0);
          for (const [a] of vertical) expect(a.x).toBeLessThan(PHONE_COLUMN);
        });
      }
    });
  }

  it("draws no route to a glow the coach covers", () => {
    const under = glowBox(box(40, 600, 340, 640));
    expect(overlaps(under, PHONE_COACH)).toBe(true);
    expect(route(PHONE_COACH, under)).toBeNull();
  });

  it("turns the quarter circle the way the route turns", () => {
    // Up out of the coach, then left: a turn to the left, anticlockwise on the screen.
    const [coach, glow] = LAYOUTS["a title above and left of the coach"];
    const arc = commands(pathOf(route(coach, glow))).find(([c]) => c === "A");
    expect(arc[1][4]).toBe(0);
  });
});

describe("glowBox and endBox", () => {
  it("is the target's box with the gap outside it all round", () => {
    expect(glowBox(box(10, 20, 110, 60))).toEqual(box(10 - GAP, 20 - GAP, 110 + GAP, 60 + GAP));
  });

  it("ends the line outside the glow, its dot clear of the target by more than the glow's gap", () => {
    expect(endBox(box(10, 20, 110, 60))).toEqual(box(10 - REACH, 20 - REACH, 110 + REACH, 60 + REACH));
    expect(REACH - DOT_R).toBeGreaterThan(GAP);
  });
});
