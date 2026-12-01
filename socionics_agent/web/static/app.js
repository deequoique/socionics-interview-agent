// App shell: history-API router for "/", "/interview", "/history", and the
// session bootstrap every route depends on (design.md §1-2). A GET
// /api/me failure or a 401 surfaced by any page routes back to the login
// view, remembering the route the user was trying to reach (PRD R8).

import { api } from "./api.js";
import { mountLanguageToggle } from "./components/language-toggle.js";
import { STRINGS } from "./strings.js";
import { renderLogin } from "./pages/login.js";
import { renderInterviewPage } from "./pages/interview.js";
import { renderHistoryPage } from "./pages/history.js";
import { renderReportPage } from "./pages/report.js";

const APP_ROOT = document.getElementById("app");
const NAV = document.getElementById("primary-nav");
const LOGOUT_BUTTON = document.getElementById("logout-button");

// Static shell text comes from STRINGS so index.html holds no fixed wording.
document.title = STRINGS.documentTitle;
document.getElementById("nav-interview").textContent = STRINGS.nav.interview;
document.getElementById("nav-history").textContent = STRINGS.nav.history;
LOGOUT_BUTTON.textContent = STRINGS.nav.logout;
mountLanguageToggle(document.getElementById("language-toggle"));

const KNOWN_ROUTES = new Set(["/", "/interview", "/history"]);
const DEFAULT_ROUTE = "/interview";
// "/report/<run_id>" is the one dynamic route; the id shape is checked by the
// server (unknown or foreign ids render "not found"), here only the path form.
const REPORT_ROUTE = /^\/report\/([A-Za-z0-9_-]+)$/;

function isKnownRoute(path) {
  return KNOWN_ROUTES.has(path) || REPORT_ROUTE.test(path);
}

let currentTeardown = null;
// Advanced on every teardown. A page may only act through requireLogin /
// navigate wrappers bound to its own generation, so a request that settles
// after the page is gone cannot re-mount login or re-route over the view
// the person is now using.
let pageGeneration = 0;

function setNavVisible(visible) {
  NAV.hidden = !visible;
}

function markCurrentNav(path) {
  for (const link of NAV.querySelectorAll("a")) {
    if (new URL(link.href).pathname === path) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

function teardownCurrentPage() {
  pageGeneration += 1;
  if (currentTeardown) {
    try {
      currentTeardown();
    } catch {
      // A page's own teardown must never block navigating away from it.
    }
    currentTeardown = null;
  }
}

function mount(path) {
  teardownCurrentPage();
  const generation = pageGeneration;
  const pageRequireLogin = (...args) => {
    if (generation === pageGeneration) requireLogin(...args);
  };
  const pageNavigate = (...args) => {
    if (generation === pageGeneration) navigate(...args);
  };
  APP_ROOT.innerHTML = "";
  markCurrentNav(path);
  if (path === "/interview") {
    setNavVisible(true);
    currentTeardown = renderInterviewPage(APP_ROOT, {
      requireLogin: pageRequireLogin,
      navigate: pageNavigate,
    });
  } else if (path === "/history") {
    setNavVisible(true);
    currentTeardown = renderHistoryPage(APP_ROOT, { requireLogin: pageRequireLogin });
  } else if (REPORT_ROUTE.test(path)) {
    setNavVisible(true);
    const runId = REPORT_ROUTE.exec(path)[1];
    currentTeardown = renderReportPage(APP_ROOT, { requireLogin: pageRequireLogin, runId });
  }
  APP_ROOT.focus();
}

function mountLogin(options) {
  teardownCurrentPage();
  setNavVisible(false);
  APP_ROOT.innerHTML = "";
  renderLogin(APP_ROOT, options);
  APP_ROOT.focus();
}

/**
 * Any page module calls this on a 401 (PRD R8): renders the login view in
 * place, deliberately leaving the address bar showing `intendedPath` (never
 * redirected to "/") so a reload while logged out re-derives the same
 * intended route from `location.pathname` itself -- no separate "where was
 * I going" storage to keep in sync with the URL.
 */
export function requireLogin(intendedPath) {
  const target = isKnownRoute(intendedPath) && intendedPath !== "/" ? intendedPath : DEFAULT_ROUTE;
  mountLogin({
    intendedPath: target,
    onLoggedIn: (path) => navigate(path || target, { replace: true }),
  });
}

export function navigate(path, { replace = false } = {}) {
  const target = isKnownRoute(path) ? path : DEFAULT_ROUTE;
  if (replace) history.replaceState({}, "", target);
  else history.pushState({}, "", target);
  route(target);
}

async function checkSession() {
  try {
    const { data } = await api.get("/api/me");
    return { status: data.consent_required ? "consent_required" : "ok", me: data };
  } catch {
    return { status: "unauthenticated", me: null };
  }
}

async function route(path) {
  const target = isKnownRoute(path) ? path : DEFAULT_ROUTE;
  const session = await checkSession();

  if (session.status === "ok") {
    if (path === "/") {
      navigate(DEFAULT_ROUTE, { replace: true });
      return;
    }
    mount(target === "/" ? DEFAULT_ROUTE : target);
    return;
  }

  if (session.status === "consent_required") {
    const intendedPath = target === "/" ? DEFAULT_ROUTE : target;
    mountLogin({
      step: "consent",
      intendedPath,
      onLoggedIn: (nextPath) => navigate(nextPath || intendedPath, { replace: true }),
    });
    return;
  }

  requireLogin(target === "/" ? DEFAULT_ROUTE : target);
}

document.addEventListener("click", (event) => {
  const anchor = event.target.closest("a[data-nav]");
  if (!anchor) return;
  const url = new URL(anchor.getAttribute("href"), window.location.origin);
  if (url.origin !== window.location.origin) return;
  event.preventDefault();
  navigate(url.pathname);
});

LOGOUT_BUTTON.addEventListener("click", async () => {
  LOGOUT_BUTTON.disabled = true;
  try {
    await api.post("/api/auth/logout");
  } catch {
    // Best-effort: the user is sent back to the login screen regardless.
  } finally {
    LOGOUT_BUTTON.disabled = false;
  }
  requireLogin(DEFAULT_ROUTE);
});

window.addEventListener("popstate", () => route(window.location.pathname));

route(window.location.pathname);
