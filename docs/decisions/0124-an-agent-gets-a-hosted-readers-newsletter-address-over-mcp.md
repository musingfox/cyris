---
status: accepted
date: 2026-12-25
decision-makers: "the owner"
---

# An agent gets a hosted reader's newsletter address over MCP, behind a flag

## Context and Problem Statement

A hosted reader's digest takes newsletters at its own address. Most newsletter sites refuse that
address or send it a confirmation the reader never sees, so the settings page's Inbox tells the reader
to subscribe with their own email and have Gmail forward to the digest's address, in four steps they
carry out by hand. A reader who asks their own AI tool, connected to Cyris over MCP, to set this up
gets nothing: no MCP tool answers the address.
[ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md) keeps the tools to sources:
"No tool … reads mail, or touches the account".

Neither can the agent set up the forwarding itself. Gmail's API adds a forwarding address only for a
Workspace domain's delegated service account, never for a personal account, and none of the Gmail
connectors the AI tools offer were found to create a forwarding rule or filter. What the agent can do
is tell the reader the address and the steps for their own mail service.

The owner decided on 2026-12-25 that an MCP tool may give a reader's own AI tool their newsletter
address and the steps to forward to it, for Gmail, Outlook and iCloud Mail, and that Cyris confirming
Gmail's verification on the reader's behalf is a separate decision.

## Decision Drivers

* A reader can ask the AI tool they already use to help them forward newsletters.
* The address takes mail from anyone who holds it into the digest: it is not a secret, but it should
  not travel further than the reader's own tools.
* An agent that reads an issue's outside text should gain nothing more to act on.
* The steps are another company's interface, which changes without notice.
* New hosted features deploy turned off (the owner's rule of 2026-12-17).

## Considered Options

* An MCP tool answers the address and the steps for each mail service.
* The agent drives the reader's mailbox in a browser.
* The agent forwards issues one by one through a mail connector.
* Cyris confirms Gmail's forwarding verification itself.

## Decision Outcome

Chosen option: "an MCP tool answers the address and the steps for each mail service", because it is
the one that works for every reader whose AI tool can connect, asks no new access of their mailbox, and
writes nothing.

* **The scope widens from sources to the address.** The MCP tools, ADR-0076's "sources alone", may
  now also answer the tenant's newsletter address, as its Inbox shows it, and the steps to forward to
  it. `get_forwarding_setup` (`workers/app/src/hosted_mcp_forwarding.js`) takes no argument, reads the
  registry's address of the token's own tenant and nothing else, and writes nothing. With no address,
  or no inbound domain, it says so and gives no steps.
* **Which tokens.** Only a token that manages sources, the check `add_sources` makes, and an OAuth
  grant, which opens the same. A read-only token is not shown the tool, and a call by it is a tool
  error that reads nothing, as a source tool's is.
* **No mail, no verification link.** The tool never reads the tenant's waiting mail, so it never
  answers Gmail's verification link or code. That link is what tells Gmail the address's owner agreed
  to take the reader's mail; it stays on Cyris's own page, where the reader opens it. Waiting mail is
  also text outsiders wrote, which the agent would read as it reads an issue. Cyris confirming the
  verification itself (the fourth option) is not decided here.
* **Steps by service.** Gmail's are the Inbox guide's: add a forwarding address, open the verification
  under Inbox, then a filter that forwards only the newsletters. Outlook's are a rule with *Redirect
  to*, which keeps the newsletter's sender, where *Forward to* would make it the reader
  ([ADR-0050](0050-mail-from-an-unknown-sender-becomes-a-source-the-reader-keeps-or-stops.md)); a
  work or school Microsoft 365 account is often barred from forwarding outside its organisation.
  iCloud Mail's are a rule on iCloud.com. Each starts by telling the reader to subscribe with their
  own address, and the answer says forwarding acts only on mail that arrives after it. The words are
  catalog keys (`mcp.forwarding_*`), in the tenant's language like every other tool's;
  `workers/app/src/hosted_forwarding.json` names each service's help page the steps were written from
  and the day it was read. The answer gives each service's help page address; the day stays in the
  file.
* **The address stays with the reader.** The tool's description says when to use it and that the
  address is only for setting up the reader's own forwarding, never to be sent to anyone else or
  posted. The server's instructions are unchanged: the tool's sentence does not fit under the length
  the instructions are held to in Traditional Chinese, so the description stands alone.
* **Behind a flag.** The tool is on only while the Flagship flag `mcp-forwarding-setup` is on for the
  tenant ([ADR-0109](0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)),
  asked with the tenant id alone. Off, absent or failing, the tool is not listed, a call of it is an
  unknown tool's, and the other five tools are as before. While it is on, the OAuth consent page adds
  a line saying the tool can get the newsletter address; off, the page is as it was. The flag holds the
  feature back until the steps have been walked in real mailboxes and the owner has decided whether to
  mail readers the privacy policy's change before turning it on for them.
* **The flag is asked at each call, not at consent.** Once the flag is on for a tenant, an AI tool the
  reader connected before, by an OAuth grant already approved or a connection key that manages
  sources, gets the address at its next call, though the consent page that reader approved had no line
  about it. So the decision whether to tell readers comes before turning the flag on for them. And if
  the flag's answer times out while the consent page is drawn, the page leaves the line out, yet the
  grant it approves still gets the address once the flag answers again.
* **The privacy policy says so.** Its sentence on a reader's AI tool names the newsletter address
  among what the tool can get when allowed, and that it goes on to that tool's language model.

### Consequences

* Good, because a reader can ask their AI tool for help with forwarding and get their own address
  with steps for the service they use.
* Bad, because the address now reaches the AI tool's model provider, and an agent misled by an
  issue's text could repeat it elsewhere. Mail from a new sender at the address is held as a new
  source the reader keeps or stops (ADR-0050), and the operator can replace the address, so the harm
  is mail the reader did not ask for.
* Bad, because the steps describe other companies' pages, which change; the help page and the day
  each was read are kept beside them so that they can be checked again.
* Neutral, because the tool writes nothing and reads only the address, so it adds nothing a misled
  agent could change.

### Confirmation

Vitest over the hosted Worker's real `/mcp`, registry and tenant objects
(`workers/app/test/hosted_mcp_forwarding.test.js`, `workers/app/test/hosted_oauth.test.js`) holds: with
the flag on, a token that manages sources lists the tool and gets its own tenant's address and the
three services' steps; a read-only token is refused and nothing is read; with the flag off or no FLAGS
binding the tool is not listed and a call is an unknown tool's; another tenant's token never gets this
tenant's address; with no address the answer says so with no steps; the answer holds no mail, no
verification link or code and no token, even with Gmail's verification waiting; the consent page has
its extra line only while the flag is on for the reader's tenant. The steps are checked by the owner in
real mailboxes after the deploy.

## Pros and Cons of the Options

### The agent drives the reader's mailbox in a browser

* Good, because the reader would not follow any steps.
* Bad, because it needs an agent that controls a browser signed in to the reader's mail, which every
  other mail in that box could mislead.

### The agent forwards issues one by one through a mail connector

* Good, because it works for issues already received, which a forwarding rule does not send.
* Bad, because it takes one call per issue for as long as the reader subscribes. It suits catching up
  on old issues, not the standing setup.

### Cyris confirms Gmail's forwarding verification itself

* Good, because it removes the step readers find hardest.
* Bad, because Cyris would act on mail outsiders send to the address. Left for its own decision.
