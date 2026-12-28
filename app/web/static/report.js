"use strict";

// The report has been opened, so it's no longer new. Failing only leaves the "New" mark in place.
api(`/api/reports/${document.currentScript.dataset.report}/seen`).catch(() => {});
