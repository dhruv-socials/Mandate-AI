// Shared state and the smallest helpers.

/* Mandate web app: a small hash-routed single-page app over the gateway's JSON API. */

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export const state = {
  config: null,
  data: null,
  products: new Map(),
  mandateId: null,
  view: "home",
  busy: false,
  activityFilter: "all",
  activityQuery: "",
  activityRange: "all",
  attacks: null,
  attackRun: null,
  chatStarted: false,
};

export const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
export const sleep = (ms) => new Promise((r) => setTimeout(r, REDUCED ? 0 : ms));
