/* Pre-paint theme bootstrap (#51, #117): applies the stored theme before
 * first paint so the wrong theme never flashes. External file so the
 * CSP can forbid inline scripts (#117). */
(function () {
  try {
    var p = localStorage.getItem('rd_theme') || 'dark';
    if (p === 'auto') p = matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', p);
  } catch (_) {}
})();

/* Shell bootstrap: decide touch vs desktop chrome before first paint so the
 * toolbar never jumps between the phone overlay and the desktop dock.
 * A fine pointer that can hover means a real mouse/trackpad: docked toolbar,
 * dialog menus, hover states, cursor affordances. Touch-first devices keep
 * the mobile shell even when a keyboard cover reports a fine pointer, unless
 * the user forces one with ?shell=desktop|touch (handy for debugging). */
(function () {
  try {
    var forced = (location.search.match(/[?&]shell=(desktop|touch)/) || [])[1];
    var desk;
    if (forced) desk = forced === 'desktop';
    else {
      var mq = window.matchMedia;
      desk = !!(mq && mq('(hover: hover) and (pointer: fine)').matches);
    }
    document.documentElement.setAttribute('data-shell', desk ? 'desktop' : 'touch');
    if (desk) document.documentElement.classList.add('desktop');
  } catch (_) {}
})();
