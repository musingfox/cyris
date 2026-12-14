// The tour pointer's geometry (UI spec §4 tour pointer; ADR-0093): pure, so Node tests it with no
// page (workers/app/test/tour_route.test.js). tour.js measures the boxes and draws what this returns.
// A box is `{left, top, right, bottom}` in the window's pixels.
//
// The route is a throwaway prototype's the owner approved: runs horizontal and vertical only,
// leaving the coach outward from its edge so it crosses none of its words, joined by quarter turns;
// on a phone, up the window's left margin. Two changes: a target beside and above the coach is
// reached up the coach's own column, so the line passes over no article's text; and on a phone the
// line climbs the coach's own left edge line, so its one turn has room to be a full quarter circle.

// Drawing geometry (spec §2): the glow's box round its target, how far from the target the line
// ends, its dot's centre there clear of the target's text, and the radius of the line's turns.
export const GAP = 4;
export const REACH = 12;
export const DOT_R = 4.5;
export const BEND = 10;

// The glow's box: the target's, the gap outside it all round.
export const glowBox = (r, gap = GAP) => ({
  left: r.left - gap,
  top: r.top - gap,
  right: r.right + gap,
  bottom: r.bottom + gap,
});

// Where the line ends: the box REACH outside the target's, in the glow's light.
export const endBox = (r) => glowBox(r, REACH);

// Two boxes share some area.
export const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));

// The route from the coach's box `c` (its corner radius `c.radius`, if any) to the box `t` it ends
// on, as its corner points, or null when the two overlap. Facing each other across a gap, one straight run; beside the coach and above it, up
// out of its top and across into the target's facing edge; otherwise out of the coach's edge
// nearest the target, then one turn into the target's edge near its end that faces the coach. A
// target above the coach (a phone's sheet) is reached by the window's left margin: out of the
// coach's left edge where its rounded corner ends, straight up that edge's line, then one turn in
// to the target's left edge; a target at the page's own edge, which leaves no room for that turn,
// has the line end level with its middle, beside it.
//
// `via`, "above" or "below", has a target beside the coach entered by its top or bottom edge
// instead of its facing edge, its last run clear of that edge by two turns: a target with controls
// beside it on its line (an ↑ beside its ↓, a Briefs row's title beside its votes) is reached
// without the line crossing them. The run comes out of the coach's facing edge when that height is
// level with it, or up the coach's own column when it is above.
export function route(c, t, bend = BEND, via = null) {
  const inset = 2 * bend;
  if (via && (t.right <= c.left || t.left >= c.right)) {
    const toLeft = t.right <= c.left;
    const y = via === "below" ? t.bottom + inset : t.top - inset;
    const edge = via === "below" ? t.bottom : t.top;
    const x1 = toLeft
      ? clamp(t.left + 3 * bend, t.left + inset, t.right - inset)
      : clamp(t.right - 3 * bend, t.left + inset, t.right - inset);
    if (y >= c.top + inset && y <= c.bottom - inset) return [{ x: toLeft ? c.left : c.right, y }, { x: x1, y }, { x: x1, y: edge }];
    if (y < c.top) {
      const x = toLeft ? c.left + inset : c.right - inset;
      return [{ x, y: c.top }, { x, y }, { x: x1, y }, { x: x1, y: edge }];
    }
  }
  if (t.right <= c.left || t.left >= c.right) {
    const toLeft = t.right <= c.left;
    const x0 = toLeft ? c.left : c.right;
    const lo = Math.max(c.top, t.top) + inset;
    const hi = Math.min(c.bottom, t.bottom) - inset;
    if (lo <= hi) {
      const y = clamp((t.top + t.bottom) / 2, lo, hi);
      return [{ x: x0, y }, { x: toLeft ? t.right : t.left, y }];
    }
    // Above the coach: up out of its top, in the coach's own column, which holds no text, then
    // across into the target's facing edge, beside the target's line rather than over the page's.
    if (t.bottom <= c.top) {
      const x = toLeft ? c.left + inset : c.right - inset;
      const y = (t.top + t.bottom) / 2;
      return [{ x, y: c.top }, { x, y }, { x: toLeft ? t.right : t.left, y }];
    }
    const y0 = clamp((t.top + t.bottom) / 2, c.top + inset, c.bottom - inset);
    const x1 = toLeft
      ? clamp(t.right - 3 * bend, t.left + inset, t.right - inset)
      : clamp(t.left + 3 * bend, t.left + inset, t.right - inset);
    return [{ x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: t.bottom <= y0 ? t.bottom : t.top }];
  }
  if (t.bottom <= c.top || t.top >= c.bottom) {
    const above = t.bottom <= c.top;
    const y0 = above ? c.top : c.bottom;
    if (above && t.left - c.left >= bend) {
      const ys = Math.min(c.top + (c.radius ?? 0), (c.top + c.bottom) / 2);
      const y1 = (t.top + t.bottom) / 2;
      return [{ x: c.left, y: ys }, { x: c.left, y: y1 }, { x: t.left, y: y1 }];
    }
    // A target at the page's own edge leaves the margin no room for a turn: the line climbs the
    // margin as before and ends level with the target's middle, beside it, in its light.
    if (above && t.left <= c.left + bend && t.right > c.left + bend) {
      const ys = Math.min(c.top + (c.radius ?? 0), (c.top + c.bottom) / 2);
      return [{ x: c.left, y: ys }, { x: c.left, y: (t.top + t.bottom) / 2 }];
    }
    const lo = Math.max(c.left, t.left) + inset;
    const hi = Math.min(c.right, t.right) - inset;
    if (lo <= hi) {
      const x = clamp((t.left + t.right) / 2, lo, hi);
      return [{ x, y: y0 }, { x, y: above ? t.bottom : t.top }];
    }
    const x0 = clamp((t.left + t.right) / 2, c.left + inset, c.right - inset);
    const y1 = (t.top + t.bottom) / 2;
    return [{ x: x0, y: y0 }, { x: x0, y: y1 }, { x: t.right <= x0 ? t.right : t.left, y: y1 }];
  }
  return null;
}

const run = (a, b) => Math.abs(b.x - a.x) + Math.abs(b.y - a.y);

// The SVG path: straight runs (L) and, at each corner, a quarter circle (A) of radius `bend`, or
// less where a run is too short for it: a run between two turns gives each half its length, the
// first and the last give their one turn the whole.
export function pathOf(points, bend = BEND) {
  let d = `M${points[0].x},${points[0].y}`;
  const last = points.length - 1;
  for (let i = 1; i < last; i++) {
    const a = points[i - 1];
    const b = points[i];
    const n = points[i + 1];
    const r = Math.min(bend, run(a, b) / (i === 1 ? 1 : 2), run(b, n) / (i + 1 === last ? 1 : 2));
    const inX = Math.sign(b.x - a.x);
    const inY = Math.sign(b.y - a.y);
    const outX = Math.sign(n.x - b.x);
    const outY = Math.sign(n.y - b.y);
    // Clockwise on the screen, whose y runs down, when the turn is to the right.
    const sweep = inX * outY - inY * outX > 0 ? 1 : 0;
    d += ` L${b.x - inX * r},${b.y - inY * r} A${r},${r} 0 0 ${sweep} ${b.x + outX * r},${b.y + outY * r}`;
  }
  return `${d} L${points[last].x},${points[last].y}`;
}
