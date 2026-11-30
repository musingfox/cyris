// The interest map's layout (UI spec section 6, interest): d3-force, from the vendored bundle's
// `d3`, run for a fixed number of ticks with no timer, so one graph in one order always lands on
// the same positions. It sets `interestLayout`, which the map script calls and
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

    const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

    // `tags` in the order the page lists them, `edges` as [a, b] pairs of those tags, in a
    // `width` × `height` box; the answer maps each tag to its centre [x, y].
    globalThis.interestLayout = (tags, edges, width, height) => {
        const nodes = tags.map((id) => ({id}));
        const links = edges.map(([source, target]) => ({source, target}));
        const sim = d3.forceSimulation(nodes).stop()
            .alphaDecay(1 - Math.pow(0.001, 1 / TICKS))
            .velocityDecay(VELOCITY_DECAY);
        // d3 seeds the nodes on a spiral around the origin; move it to the box's centre.
        for (const node of nodes) { node.x += width / 2; node.y += height / 2; }
        const keepInside = () => {
            for (const node of nodes) {
                node.x = clamp(node.x, RADIUS, width - RADIUS);
                node.y = clamp(node.y, RADIUS, height - RADIUS);
            }
        };
        sim.force('link', d3.forceLink(links).id((d) => d.id).distance(LINK_DISTANCE).strength(1))
            .force('charge', d3.forceManyBody().strength(CHARGE).distanceMax(CHARGE_DISTANCE_MAX))
            .force('collide', d3.forceCollide(COLLIDE_RADIUS).iterations(COLLIDE_ITERATIONS))
            // Shifts the mean back to the centre each tick: a rigid move that squeezes no group.
            .force('centre', d3.forceCenter(width / 2, height / 2));
        for (let i = 0; i < TICKS; i++) { sim.tick(); keepInside(); }
        sim.force('link', null).force('charge', null).alpha(1);
        for (let i = 0; i < SETTLE_TICKS; i++) { sim.tick(); keepInside(); }
        return Object.fromEntries(nodes.map((node) => [node.id, [node.x, node.y]]));
    };
})();
