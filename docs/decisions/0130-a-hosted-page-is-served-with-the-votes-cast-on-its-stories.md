---
status: accepted
date: 2027-01-02
decision-makers: "the owner"
---

# A hosted page is served with the votes cast on its stories

## Context and Problem Statement

A hosted page is sandboxed to an opaque origin
([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)), where `localStorage` throws. The vote
script remembers a vote there, so on a hosted page a vote showed only until the page was reloaded
([ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md) accepted that). A
reader who came back to an issue could not tell which stories they had voted on, or that the vote had
landed. How does the page learn the votes already cast on it?

## Considered Options

* The Worker puts them in the page as it serves it
* The page's probe, `GET /api/vote`, answers them
* The sandbox allows the page its own storage

## Decision Outcome

Chosen option: "The Worker puts them in the page as it serves it". The Worker reads the URLs of the
page's vote groups from the stored HTML, looks up those alone in the tenant's object, and adds
`<meta name="cyris-votes">` beside the vote token. A vote still in `hosted_votes` wins over the one a
run applied to `stored_articles`, since it is the later one. Only a page served with a vote token gets
it, and a lookup that fails serves the page with no vote shown.

* The probe does not know the page it is asked from. It would answer every vote the reader ever cast,
  which grows without end, or take the page's list of URLs, which is too long for a GET.
* `allow-same-origin` would give the page the reader's cookie, which is what the sandbox is for.

### Consequences

* Good, because a vote shows on every device the reader opens the issue on, not only where it was cast.
* Bad, because serving an issue costs one more query of the tenant's object.
* Neutral, because a page rendered before this has no script that reads the votes, and shows none
  until it is rendered again.
