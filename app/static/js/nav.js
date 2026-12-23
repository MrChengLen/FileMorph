// SPDX-License-Identifier: AGPL-3.0-or-later
document.addEventListener('DOMContentLoaded', function () {
  // Below 1024 px the links sit behind the Menu button. Returns a function that
  // closes the menu (null on a page without one) for the language picker.
  function setUpMenu() {
    const toggle = document.getElementById('nav-toggle');
    const menu = document.getElementById('nav-mobile-menu');
    // Pages with minimal chrome (/cancel) render neither the toggle nor the menu;
    // the language choice below is set up all the same.
    if (!toggle || !menu) return null;
    // The backdrop (base.html) is optional: during a deploy, a page rendered
    // without it can get this script, and its menu still works.
    const backdrop = document.getElementById('nav-backdrop');
    const bar = toggle.closest('nav');
    function setOpen(open) {
      menu.classList.toggle('hidden', !open);
      backdrop?.classList.toggle('hidden', !open);
      toggle.setAttribute('aria-expanded', String(open));
    }
    toggle.addEventListener('click', function () {
      setOpen(menu.classList.contains('hidden'));
    });
    // A tap beside the open menu lands on the backdrop and only closes the menu.
    // click, not pointerdown: closed on pointerdown, the backdrop would be gone
    // before the tap's click, which would then land on the page the closing menu
    // had just moved up. iOS sends that click, unlike one for a tap on plain text
    // (the language choice below), as the backdrop listens for it itself.
    backdrop?.addEventListener('click', function () {
      setOpen(false);
    });
    // A file dragged in beside the open menu would be dropped on the backdrop, and
    // the browser would open it itself: the drag closes the menu, so the drop
    // reaches the page.
    backdrop?.addEventListener('dragenter', function () {
      setOpen(false);
    });
    // The bar is sticky, so an open menu would stay over the section a link such as
    // /#self-hosted scrolls to: following any link in it closes it.
    menu.addEventListener('click', function (e) {
      if (e.target.closest('a')) setOpen(false);
    });
    // Escape anywhere in the bar or on the bare page closes the menu and hands the
    // focus back to its button; a field elsewhere (the /formats search) keeps its
    // own Escape.
    document.addEventListener('keydown', function (e) {
      const fromBar = e.target === document.body || bar.contains(e.target);
      if (e.key === 'Escape' && fromBar && !menu.classList.contains('hidden')) {
        setOpen(false);
        toggle.focus();
      }
    });
    // An open menu would also cover the element the keyboard focus moves on to,
    // so focus leaving the bar closes it, if it shows (:focus-visible). A press on
    // a link or button focuses it in Chromium and Firefox without showing it:
    // closing the menu then would move the page under the pointer before the
    // click lands.
    document.addEventListener('focusin', function (e) {
      const open = !menu.classList.contains('hidden');
      if (open && !bar.contains(e.target) && e.target.matches(':focus-visible')) setOpen(false);
    });
    return function () {
      setOpen(false);
    };
  }

  // The language choice: the flag button opens a panel with one link per language.
  function setUpLanguagePicker(closeMenu) {
    const langPicker = document.getElementById('lang-picker');
    const langToggle = document.getElementById('lang-toggle');
    const langMenu = document.getElementById('lang-menu');
    if (!langPicker || !langToggle || !langMenu) return;
    function isOpen() {
      return !langMenu.classList.contains('hidden');
    }
    function setOpen(open) {
      // The panel would hang over the bar's open menu: one layer at a time, so
      // opening the panel closes the menu first (closeMenu is null without one).
      if (open && closeMenu) closeMenu();
      langMenu.classList.toggle('hidden', !open);
      langToggle.setAttribute('aria-expanded', String(open));
    }
    langToggle.addEventListener('click', function () {
      setOpen(!isOpen());
    });
    // pointerdown, not click: iOS sends no click for a tap on plain text, so a tap
    // beside the panel would leave it open. The Menu button is outside the picker
    // too, so opening the menu closes the panel: again one layer at a time.
    document.addEventListener('pointerdown', function (e) {
      if (isOpen() && !langPicker.contains(e.target)) setOpen(false);
    });
    // Tabbing on closes the panel. A click on the panel's padding also takes the
    // focus off the button, but to nowhere (relatedTarget is null): that keeps it open.
    langPicker.addEventListener('focusout', function (e) {
      if (isOpen() && e.relatedTarget && !langPicker.contains(e.relatedTarget)) setOpen(false);
    });
    // Escape closes it and hands the focus back to the button. The focus can sit on
    // the bare page: WebKit does not focus a button that was clicked.
    document.addEventListener('keydown', function (e) {
      const fromPicker = e.target === document.body || langPicker.contains(e.target);
      if (e.key === 'Escape' && fromPicker && isOpen()) {
        setOpen(false);
        langToggle.focus();
      }
    });
  }

  setUpLanguagePicker(setUpMenu());
});
