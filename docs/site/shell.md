---
site: true
search-facets: kind, namespace
style: default, layout, fabricgym
plugins: _style
title-case: API, CLI, RFC, SONiC
repo-url: https://github.com/keysight/fabricgym/blob/main/{path}
---
[//]: # (The hand-written pages are mounted here. The build mounts what is generated beside them with --mount.)

[[mount source="." exclude="shell.md,_style,seams" nav-sort="links"]]

::: header {.topbar}
**[FabricGym](./index.md)**

[[pages depth="1"]]

[[search]]

[[theme-toggle]]
:::

::: nav {.sidebar aria-label="Section"}
[[pages from="section"]]
:::

[[breadcrumb]]

[[content]]

[[toc]]

[[prev-next]]

<script>
/* A chevron on every entry with entries under it, in the section sidebar
   and the contents rail alike, which opens or closes them. Without this
   script both lists stay as layout.css draws them. */
const chevron = (li, open, onToggle) => {
  const name = li.querySelector(":scope > a")?.textContent.replace(/\u200b/g, "") ?? "";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "nav-toggle";
  const show = (state) => {
    li.dataset.open = state;
    button.setAttribute("aria-expanded", state);
    button.setAttribute("aria-label", (state ? "Collapse " : "Expand ") + name);
  };
  show(open);
  button.addEventListener("click", () => {
    show(li.dataset.open !== "true");
    onToggle();
  });
  li.prepend(button);
};

/* The sidebar nests its lists. A branch starts as the layout shows it: open
   on the path to this page, and throughout a small section. */
document.querySelectorAll(".sidebar li:has(> ul)").forEach((li) => {
  chevron(li, getComputedStyle(li.querySelector(":scope > ul")).display !== "none", () => {});
});

/* The contents rail is one flat list, each entry marked with its depth, so
   an entry's branch is the run of deeper entries after it. Every branch
   starts open; an entry is hidden while any entry above it is closed. */
document.querySelectorAll("nav.toc > ol").forEach((list) => {
  const items = [...list.children];
  const depth = (li) => Number(/\btoc-d(\d)/.exec(li.className)?.[1] ?? 0);
  const update = () => {
    const above = [];
    for (const li of items) {
      while (above.length && depth(above.at(-1)) >= depth(li)) above.pop();
      li.style.display = above.some((a) => a.dataset.open === "false") ? "none" : "";
      if (li.querySelector(":scope > .nav-toggle")) above.push(li);
    }
  };
  items.forEach((li, i) => {
    if (items[i + 1] && depth(items[i + 1]) > depth(li)) chevron(li, true, update);
  });
});
</script>
