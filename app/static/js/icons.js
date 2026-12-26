// The icon set.

// ------------------------------------------------------------------ icons
export const I = {
  home: '<path d="M3 11 12 4l9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
  agent: '<path d="M12 3v3M7 9h10a3 3 0 0 1 3 3v4a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-4a3 3 0 0 1 3-3z"/><circle cx="9" cy="14" r="1.2"/><circle cx="15" cy="14" r="1.2"/>',
  approvals: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  activity: '<path d="M4 6h16M4 12h16M4 18h10"/>',
  mandates: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/><path d="M10 16c1.5-2 2.5-2 3 0s1.5 1 2.5-.5"/>',
  security: '<path d="M12 3 5 6v5c0 4.5 3 8.5 7 10 4-1.5 7-5.5 7-10V6z"/><path d="m9 12 2 2 4-4"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  download: '<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/>',
  print: '<path d="M7 9V4h10v5"/><rect x="4" y="9" width="16" height="8" rx="2"/><path d="M7 14h10v6H7z"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  cart: '<path d="M6 6h15l-1.5 9h-12z"/><path d="M6 6 5 3H2"/><circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/>',
  wallet: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18M16 14h2"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  xCircle: '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17.5v.01"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M17 6l3 3"/>',
  store: '<path d="M4 9h16l-1-5H5z"/><path d="M5 9v11h14V9"/><path d="M9 20v-6h6v6"/>',
  shield: '<path d="M12 3 5 6v5c0 4.5 3 8.5 7 10 4-1.5 7-5.5 7-10V6z"/>',
  inbox: '<path d="M3 13h5l2 3h4l2-3h5"/><path d="M5 5h14l2 8v6H3v-6z"/>',
  // the four gateway checks, drawn as one pictogram family
  ckSig: '<path d="M4.5 19.5h4L19 9l-4-4L4.5 15.5z"/><path d="m13 7 4 4"/><path d="M13 19.5h6.5"/>',
  ckMandate: '<path d="M7 3.5h7.5L19 8v12.5H7z"/><path d="M14.5 3.5V8H19"/><circle cx="12.5" cy="14.5" r="2.6"/>',
  ckCart: '<path d="M3.5 5.5h2.2l2.1 9.5h9.7l2-7H7"/><circle cx="9" cy="19" r="1.4"/><circle cx="16.5" cy="19" r="1.4"/>',
  ckRules: '<path d="M12 4v16M8 20h8M5.5 8h13"/><path d="m5.5 8-2.5 6h5zM18.5 8 16 14h5z"/>',
};
export const icon = (name, cls = "i") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${I[name]}</svg>`;

export const NAV = [
  { id: "home", label: "Home", icon: "home", tab: true },
  { id: "agent", label: "Agent", icon: "agent", tab: true },
  { id: "approvals", label: "Approvals", icon: "approvals", tab: true, badge: true },
  { id: "activity", label: "Activity", icon: "activity", tab: true },
  { id: "mandates", label: "Mandates", icon: "mandates", tab: false },
  { id: "security", label: "Security", icon: "security", tab: true },
];

export const VIEWS = {
  home: ["Home", "Your agent's spending at a glance"],
  agent: ["Shopping agent", "Ask it to buy something. Your mandate decides what goes through."],
  approvals: ["Approvals", "Purchases waiting for your approval"],
  activity: ["Activity", "Every purchase and every blocked attempt"],
  mandates: ["Mandates", "The signed limits your agent shops within"],
  security: ["Security", "Attack the gateway and inspect the audit log"],
  profile: ["Profile", "Your details and how your card looks"],
};
