// The polls the onboarding wizard needs of a tenant's feeds (TenantDb.pollRss): before its vote cards
// are dealt, and before its first issue's run is queued. No workerd-only imports: vitest runs this
// under Node.

// The tenant's RSS feeds among `listed` (TenantDb.sourceList), in its order: the sources a card can
// come from, as `rss_sources` in onboarding_cards.py names them.
export const rssFeeds = (listed) => listed.filter((source) => source.type === "rss" && source.url);

// When a feed was last polled, well or not (ms), or 0 for never: its health record is what a poll
// writes (tenant_buffer.js), stamped as that poll began.
const polledAt = ({ health }) => Math.max(Date.parse(health?.last_ok_at ?? "") || 0, Date.parse(health?.last_failed_at ?? "") || 0);

// grade A: one poll to join and one of its own; a feed that neither records is past the source cap.
const MAX_POLLS = 2;

// Polls until no feed the tenant reads is `due(feed, polls)`, `polls` being how many this call has
// waited for: a poll already out, which pollRss joins, may have begun before a feed was added.
async function pollWhile(db, ownHosts, due) {
  for (let polls = 0; polls < MAX_POLLS; polls++) {
    const feeds = rssFeeds((await db.sourceList()) ?? []).filter((source) => source.config?.review !== "declined");
    if (!feeds.some((feed) => due(feed, polls))) return;
    await db.pollRss({ ownHosts });
  }
}

// For the vote cards: every feed polled since `since` (ms). Throws what the poll does.
export const pollForCards = (db, ownHosts, since) => pollWhile(db, ownHosts, (feed) => polledAt(feed) < since);

// For the first issue's run, which reads the buffer as it stands: every feed's last poll a good one,
// or tried again once. A poll that fails whole is logged, not thrown: the run then works from what
// the buffer holds.
export async function pollForRun(db, ownHosts) {
  const failed = ({ health }) => !health?.last_ok_at || health.consecutive_failures > 0;
  try {
    await pollWhile(db, ownHosts, (feed, polls) => (polls === 0 ? failed(feed) : !polledAt(feed)));
  } catch (error) {
    console.warn("first issue poll failed:", String(error?.message ?? error));
  }
}
