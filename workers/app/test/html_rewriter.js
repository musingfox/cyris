// A page less the feedback link the Worker puts in its site bar, which a test of the page's own
// markup compares without (hosted_feedback.js).
export const withoutFeedback = (html) => html.replace(/<a class="label feedback-link" href="[^"]*">[^<]*<\/a>/, "");

// What workerd's HTMLRewriter does to a page, which Node lacks, for the three edits the Worker makes:
// an attribute a handler sets on <html> goes on its tag, whatever a handler appends to <head> goes
// last in it, and whatever a handler puts `before` an
// `a.<class>` link goes right ahead of that link's tag (the feedback link, hosted_feedback.js).
// Tests that serve a tenant's page through hosted.js stub the global with this, as the page now
// carries a vote token and a feedback link for a signed-in reader.
export class FakeHTMLRewriter {
  rules = [];

  on(selector, handlers) {
    this.rules.push({ selector, handlers });
    return this;
  }

  transform(response) {
    const rules = this.rules;
    const body =
      response.body &&
      new ReadableStream({
        async start(controller) {
          let text = await response.text();
          for (const { selector, handlers } of rules) {
            if (selector === "html") {
              const set = [];
              handlers.element({ setAttribute: (name, value) => set.push(` ${name}="${value}"`) });
              text = text.replace(/<html\b/i, (tag) => tag + set.join(""));
              continue;
            }
            if (selector === "head") {
              const appended = [];
              handlers.element({ append: (html) => appended.push(html) });
              text = text.replace("</head>", `${appended.join("")}</head>`);
              continue;
            }
            const [, name] = /^a\.([\w-]+)$/.exec(selector) ?? [];
            if (!name) throw new Error(`FakeHTMLRewriter does not know the selector ${selector}`);
            const anchor = new RegExp(`<a\\b[^>]*\\bclass="[^"]*\\b${name}\\b[^"]*"[^>]*>`, "g");
            text = text.replace(anchor, (tag) => {
              const before = [];
              handlers.element({ before: (html) => before.push(html) });
              return before.join("") + tag;
            });
          }
          controller.enqueue(new TextEncoder().encode(text));
          controller.close();
        },
      });
    return new Response(body, response);
  }
}
