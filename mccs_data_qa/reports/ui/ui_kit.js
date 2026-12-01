// ui_kit.js: Run in the head of every page by ui_kit.theme(), before the page loads.

// Report URLs are page-relative ('files/...'), so the page must end in '/': opened at <hub>/proxy/8080
// they would resolve to <hub>/proxy/files/... and 404. Add the slash before anything loads.
if (!location.pathname.endsWith('/')) location.replace(location.pathname + '/' + location.search + location.hash);
