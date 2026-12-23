/* global fbq */
import 'bootstrap/dist/js/bootstrap.bundle';
import React from 'react';
import { createRoot } from 'react-dom/client';
import CookieConsent from './js/components/CookieConsent';
import './css/cigionline.scss';

import addInlineVideoActions from './js/inline_video_block';
import initAll from './js/design-system/init-all';
import initHeader from './js/design-system/header';
import initWelcomeNotice from './js/design-system/welcome-notice';

$(function () {
  // MAIN NAVIGATION SCROLL
  let scrollTop = 0;
  const header = $('header');
  const globalNav = header.find('#global-nav');

  $(window).on('scroll', function () {
    scrollTop = $(window).scrollTop();
    if (scrollTop >= 66) {
      header.addClass('scrolled');
      globalNav.addClass('scrolled-nav');
    } else {
      header.removeClass('scrolled');
      globalNav.removeClass('scrolled-nav');
    }
  });

  // MAIN DROPDOWN MENU ACCORDIONS
  const accordions = document.getElementsByClassName('accordion');
  for (let i = 0; i < accordions.length; i += 1) {
    accordions[i].addEventListener('click', function () {
      this.classList.toggle('active');
      const panel = this.nextElementSibling;
      if (panel.style.maxHeight) {
        panel.style.maxHeight = null;
      } else {
        panel.style.maxHeight = `${panel.scrollHeight}px`;
      }
    });
  }

  // SEARCH BAR AND MENU OPEN
  const $openSearchBtn = $('#open-search-btn');
  const $openMenuBtn = $('#open-menu-btn');
  const openMenuClass = 'opened-popup';

  $openSearchBtn.on('click', function () {
    const isOpen = $(this).hasClass('open');
    $(this).toggleClass('open');
    $(this).attr('aria-expanded', !isOpen);
    $(this).attr('aria-label', isOpen ? 'Open search' : 'Close search');

    $openMenuBtn.removeClass('open').attr('aria-expanded', false).attr('aria-label', 'Open menu');

    if ($('#popup-menu').hasClass(openMenuClass)) {
      $('body').addClass('disable-scroll');
    } else {
      $('body').toggleClass('disable-scroll');
    }

    $('#popup-menu').removeClass(openMenuClass);
    $('#popup-search').toggleClass(openMenuClass);

    setTimeout(function () {
      document.getElementById('nav-search-input').focus();
    }, 100);
  });

  $openMenuBtn.on('click', function () {
    const isOpen = $(this).hasClass('open');
    $(this).toggleClass('open');
    $(this).attr('aria-expanded', !isOpen);
    $(this).attr('aria-label', isOpen ? 'Open menu' : 'Close menu');

    $openSearchBtn
      .removeClass('open')
      .attr('aria-expanded', false)
      .attr('aria-label', 'Open search');

    if ($('#popup-search').hasClass(openMenuClass)) {
      $('body').addClass('disable-scroll');
    } else {
      $('body').toggleClass('disable-scroll');
    }

    $('#popup-search').removeClass(openMenuClass);
    $('#popup-menu').toggleClass(openMenuClass);
  });

  $(document).on('click', `.${openMenuClass}`, function () {
    $(this).removeClass(openMenuClass);
    $openSearchBtn.removeClass('open');
    $openMenuBtn.removeClass('open');
    $('body').removeClass('disable-scroll');
  });

  $('.custom-popup-inner').on('click', function (e) {
    e.stopPropagation();
  });

  $('.dropdown.custom-dropdown.keep-open').on('hide.bs.dropdown', function (e) {
    if (e.clickEvent !== undefined) {
      const target = $(e.clickEvent.target);
      if (target.hasClass('keep-open') || target.parents('.keep-open').length) {
        return false; // returning false should stop the dropdown from hiding.
      }
    }
    return true;
  });

  const $navSearchInput = $('#nav-search-input');
  const $navSearchInputDropdown = $('#nav-search-input-dropdown');
  const $navSearchInputDropdownList = $('#nav-search-input-dropdown-list');
  const $navSearchInputDropdownCount = $('#nav-search-input-dropdown-count');
  $navSearchInput.on('input', function (e) {
    const searchValue = e.target.value;
    if (searchValue) {
      $navSearchInputDropdown.addClass('show');
      const uri = `/api/search/?limit=6&offset=0&sort=relevance&searchtext=${searchValue}&exclusions=working-papers`;
      fetch(encodeURI(uri))
        .then((res) => res.json())
        .then((data) => {
          const rows = data.items.filter((v, i, a) => a.findIndex((t) => t.id === v.id) === i);
          $navSearchInputDropdownList.empty();
          $navSearchInputDropdownCount.empty();
          $navSearchInputDropdownCount.append(`Results <span>(${data.meta.total_count})<span>`);
          rows.forEach((row) =>
            $navSearchInputDropdownList.append(`<li><a href=${row.url}>${row.title}</a></li>`),
          );
        });
    } else {
      $navSearchInputDropdown.removeClass('show');
    }
  });

  const collapsibleParagraphs = document.querySelectorAll('.collapsible-paragraph-block');

  collapsibleParagraphs.forEach((paragraph) => {
    const toggleButton = paragraph.querySelector('.toggle-expand');

    if (!toggleButton) return;

    toggleButton.addEventListener('click', () => {
      paragraph.classList.toggle('collapsed');
      toggleButton.setAttribute('aria-expanded', !paragraph.classList.contains('collapsed'));
    });
  });

  // DESIGN SYSTEM — run every DS init scoped to the document (idempotent).
  initAll(document);

  // DESIGN SYSTEM — primary header mega-menus (page chrome, document-scoped).
  initHeader();

  // DESIGN SYSTEM — when a composable tab panel is first shown, re-run inits
  // scoped to it: lazily-injected router results get wired, carousels that were
  // measured while hidden re-measure. (tabs.js dispatches ds:panel-shown.)
  document.addEventListener('ds:panel-shown', (e) => {
    const panel = e.detail && e.detail.panel;
    if (panel) initAll(panel);
  });
});

addInlineVideoActions();
initWelcomeNotice();

if (document.querySelector('.interactive-chart')) {
  import('./js/interactive_chart_block').then(({ default: initializeInteractiveCharts }) => {
    initializeInteractiveCharts();
  });
}

const cookieConsentContainer = document.getElementById('cigi-cookie-consent-container');
if (
  cookieConsentContainer &&
  !document.cookie.split(';').some((item) => item.includes('cigionline.accept.privacy.notice=1'))
) {
  const root = createRoot(cookieConsentContainer);
  root.render(<CookieConsent />);
}
