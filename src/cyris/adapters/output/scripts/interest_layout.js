// The interest map's layout (UI spec section 6, interest): d3-force, from the vendored bundle's
// `d3`, run for a fixed number of ticks with no timer, so one graph in one order always lands on
// the same positions. It places each tag's label too, centred under its star, cut short past a
// fixed width, and keeps every label clear of every other label and star and inside the frame.
// The circles come first: whatever the labels need, the answer always comes out of a pass that
// moves circles alone. It sets `interestLayout`, which the map script calls and
// tests/test_interest_layout.py runs as it is, outside a page.
(() => {
    // grade A: the parameters of the owner's star chart prototype (2026-11-30), tuned in Chromium
    // against the layout criteria tests/test_interest_layout.py holds: centres 28 apart, inside
    // the frame, one answer per graph, co-occurring groups apart. A retune is checked there.
    // The simulation's length; d3's own alpha decay is set so alpha reaches .001 at its end.
    const TICKS = 600;
    // Collision alone after the forces drop out, so the last pushes come from overlap only.
    const SETTLE_TICKS = 100;
    // A link's rest length, one circle's width, so co-occurring tags sit close.
    const LINK_DISTANCE = 28;
    // Repulsion, and its reach: past 180 tags no longer push, so a tag that co-occurs with
    // nothing stays inside instead of being pushed onto the frame.
    const CHARGE = -120;
    const CHARGE_DISTANCE_MAX = 180;
    // Each centre keeps a circle of RADIUS clear of the frame and of every other circle's; the
    // collision radius is one more, so two centres that touch settle past 2 * RADIUS, not at it.
    const RADIUS = 14;
    const COLLIDE_RADIUS = 15;
    const COLLIDE_ITERATIONS = 2;
    const VELOCITY_DECAY = 0.4;

    // grade A: the label's box, estimated rather than measured, so the layout needs no page and
    // answers the same before and after the web font arrives (2026-11-30). Its baseline sits
    // LABEL_BELOW under the star. Geist Mono advances .6em a glyph and the label adds .06em of
    // letter spacing; a wide glyph (CJK), which the face lacks, takes a fallback's full em. The
    // box runs from an em above the baseline to .3em below it, past the face's own extent.
    const LABEL_BELOW = 15;
    const ADVANCE = 0.66;
    const WIDE_ADVANCE = 1.06;
    const WIDE_FROM = 0x2e80;
    const ASCENT = 1;
    const DESCENT = 0.3;
    // Half the square around a star that no other tag's label may cover, the star and its ring.
    const STAR_CLEAR = 5;
    // The space kept between two boxes, and between a box and the frame.
    const GAP = 2;
    // How hard two overlapping boxes push apart each tick, as a share of their overlap: tuned on
    // real-length tags at every type scale (2026-11-30). At 1.5 a 60-tag map at the largest type
    // scale kept an overlap; at 3 the push outweighs the links and co-occurring groups mix.
    const LABEL_PUSH = 2;
    // grade A: the widest a label may be, in Geist Mono glyphs; a longer tag is cut and ends in
    // an ellipsis, and its hover panel and the page's table still give it whole (2026-11-30). A
    // reader's tags have no length limit, and the map holds up to MAX_INTEREST_NODES of them:
    // this is the widest at which 60 tags of 15 to 26 characters, with 2% to 30% of their pairs
    // co-occurring, laid out at every type scale with no label over another or a star, on 20
    // seeds each (tests/test_interest_layout.py holds one); at 10 one such map kept an overlap,
    // and at 13 most did at the largest type scale.
    const MAX_LABEL_GLYPHS = 9;
    const ELLIPSIS = '\u2026';
    // How many straightening passes each round of the end may take, how many passes moving
    // circles alone may take after it, and how many rounds: a laid-out graph needs far fewer.
    const FINAL_PASSES = 500;
    const CIRCLE_PASSES = 2000;
    const ROUNDS = 4;
    // The least distance two centres end apart, a hair past the two radii the criteria hold.
    const CLEAR = 2 * RADIUS + 0.01;

    const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

    const glyphEm = (glyph) => (glyph.codePointAt(0) >= WIDE_FROM ? WIDE_ADVANCE : ADVANCE);
    // The label a tag is drawn with: the tag, or as much of it as fits before an ellipsis within
    // MAX_LABEL_GLYPHS glyphs' width, a wide glyph counting for its own width.
    const labelText = (tag) => {
        const glyphs = [...tag];
        const room = MAX_LABEL_GLYPHS * ADVANCE;
        if (glyphs.reduce((em, glyph) => em + glyphEm(glyph), 0) <= room) return tag;
        let em = glyphEm(ELLIPSIS), kept = 0;
        while (em + glyphEm(glyphs[kept]) <= room) em += glyphEm(glyphs[kept++]);
        return glyphs.slice(0, kept).join('') + ELLIPSIS;
    };
    const labelWidth = (text, size) => [...text].reduce((em, glyph) => em + glyphEm(glyph), 0) * size;

    // How far boxes a and b, each [x, y, w, h], overlap along each axis, GAP included.
    const overlap = (a, b) => [
        Math.min(a[0] + a[2], b[0] + b[2]) - Math.max(a[0], b[0]) + GAP,
        Math.min(a[1] + a[3], b[1] + b[3]) - Math.max(a[1], b[1]) + GAP,
    ];

    // `tags` in the order the page lists them, `edges` as [a, b] pairs of those tags, in a
    // `width` × `height` box, with labels set at font size `size`. The answer maps each tag to
    // its centre [x, y], and to its label: the text drawn, the point it is centred on, its box.
    globalThis.interestLayout = (tags, edges, width, height, size) => {
        const nodes = tags.map((id) => {
            const text = labelText(id);
            const w = labelWidth(text, size);
            const side = Math.max(RADIUS, w / 2 + GAP);
            return {
                id, text, w,
                // The label's box, from the centre: [left, top, width, height].
                label: [-w / 2, LABEL_BELOW - ASCENT * size, w, (ASCENT + DESCENT) * size],
                x0: side, x1: width - side,
                y0: Math.max(RADIUS, STAR_CLEAR + GAP),
                y1: height - Math.max(RADIUS, LABEL_BELOW + DESCENT * size + GAP),
            };
        });
        const links = edges.map(([source, target]) => ({source, target}));
        const keepInside = () => {
            for (const node of nodes) {
                node.x = clamp(node.x, node.x0, node.x1);
                node.y = clamp(node.y, node.y0, node.y1);
            }
        };
        const labelBox = (node) => [node.x + node.label[0], node.y + node.label[1], node.label[2], node.label[3]];
        const starBox = (node) => [node.x - STAR_CLEAR, node.y - STAR_CLEAR, 2 * STAR_CLEAR, 2 * STAR_CLEAR];
        // Each pair of boxes that may not meet: a's label against b's label and b's star, and
        // b's label against a's star. `push` moves the two apart along the axis they overlap
        // least on, by `share` of the overlap each; it says whether any pair overlapped.
        const separate = (push, share) => {
            let any = false;
            for (let i = 0; i < nodes.length; i++) {
                for (let j = i + 1; j < nodes.length; j++) {
                    const a = nodes[i], b = nodes[j];
                    for (const [p, q] of [[labelBox(a), labelBox(b)], [labelBox(a), starBox(b)], [starBox(a), labelBox(b)]]) {
                        const [ox, oy] = overlap(p, q);
                        if (ox <= 0 || oy <= 0) continue;
                        any = true;
                        // A tie goes the way tag order does, so the answer never rests on chance.
                        if (ox < oy) {
                            const sign = p[0] + p[2] / 2 <= q[0] + q[2] / 2 ? -1 : 1;
                            push(a, b, sign * ox * share, 0);
                        } else {
                            const sign = p[1] + p[3] / 2 <= q[1] + q[3] / 2 ? -1 : 1;
                            push(a, b, 0, sign * oy * share);
                        }
                    }
                }
            }
            return any;
        };
        // A force, as d3 calls one each tick: labels push their pair apart through its velocity.
        const labelForce = () => separate((a, b, dx, dy) => {
            a.vx += dx; a.vy += dy; b.vx -= dx; b.vy -= dy;
        }, LABEL_PUSH);

        const sim = d3.forceSimulation(nodes).stop()
            .alphaDecay(1 - Math.pow(0.001, 1 / TICKS))
            .velocityDecay(VELOCITY_DECAY);
        // d3 seeds the nodes on a spiral around the origin; move it to the box's centre.
        for (const node of nodes) { node.x += width / 2; node.y += height / 2; }
        sim.force('link', d3.forceLink(links).id((d) => d.id).distance(LINK_DISTANCE).strength(1))
            .force('charge', d3.forceManyBody().strength(CHARGE).distanceMax(CHARGE_DISTANCE_MAX))
            .force('collide', d3.forceCollide(COLLIDE_RADIUS).iterations(COLLIDE_ITERATIONS))
            .force('labels', labelForce)
            // Shifts the mean back to the centre each tick: a rigid move that squeezes no group.
            .force('centre', d3.forceCenter(width / 2, height / 2));
        for (let i = 0; i < TICKS; i++) { sim.tick(); keepInside(); }
        sim.force('link', null).force('charge', null).alpha(1);
        for (let i = 0; i < SETTLE_TICKS; i++) { sim.tick(); keepInside(); }

        // The end moves whatever overlap the forces left out directly, pair by pair. `move`
        // shifts a by (dx, dy) and b the other way, each kept inside; what the frame stops of
        // a's share goes to b, so a pair against the frame still parts.
        const move = (a, b, dx, dy) => {
            const ax = a.x + dx, ay = a.y + dy;
            a.x = clamp(ax, a.x0, a.x1);
            a.y = clamp(ay, a.y0, a.y1);
            b.x = clamp(b.x - dx - (ax - a.x), b.x0, b.x1);
            b.y = clamp(b.y - dy - (ay - a.y), b.y0, b.y1);
        };
        const partCircles = () => {
            let any = false;
            for (let i = 0; i < nodes.length; i++) {
                for (let j = i + 1; j < nodes.length; j++) {
                    const a = nodes[i], b = nodes[j];
                    const dx = a.x - b.x, dy = a.y - b.y, d = Math.hypot(dx, dy);
                    if (d >= CLEAR) continue;
                    any = true;
                    const [ux, uy] = d > 0 ? [dx / d, dy / d] : [-1, 0];
                    move(a, b, ux * (CLEAR - d) / 2, uy * (CLEAR - d) / 2);
                }
            }
            return any;
        };
        const touching = () => separate(() => {}, 0);
        // Each round moves boxes and circles together until a pass finds neither overlapping,
        // then circles alone until none does, so every round ends with the circles apart and the
        // answer is always one; a round that leaves no box touching another is the last.
        for (let round = 0; round < ROUNDS; round++) {
            for (let pass = 0; pass < FINAL_PASSES; pass++) {
                const boxes = separate(move, 0.5);
                const circles = partCircles();
                if (!boxes && !circles) break;
            }
            for (let pass = 0; pass < CIRCLE_PASSES; pass++) {
                if (!partCircles()) break;
            }
            if (!touching()) break;
        }

        const centres = {}, labels = {};
        for (const node of nodes) {
            centres[node.id] = [node.x, node.y];
            labels[node.id] = {text: node.text, at: [node.x, node.y + LABEL_BELOW], box: labelBox(node)};
        }
        return {centres, labels};
    };
})();
