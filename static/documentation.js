(function () {
    'use strict';

    const app = document.querySelector('[data-docs-app]');
    if (!app) return;

    const sidebar = app.querySelector('.docs-sidebar');
    const menuButton = app.querySelector('[data-docs-menu]');
    const overlay = app.querySelector('[data-docs-overlay]');
    const searchInput = app.querySelector('[data-docs-search]');
    const searchStatus = app.querySelector('[data-docs-search-status]');
    const sections = Array.from(app.querySelectorAll('[data-docs-section]'));
    const navLinks = Array.from(app.querySelectorAll('[data-docs-nav] a'));
    const toTop = app.querySelector('[data-docs-to-top]');
    const lightbox = app.querySelector('[data-docs-lightbox-dialog]');
    const lightboxImage = lightbox ? lightbox.querySelector('img') : null;
    const lightboxTitle = lightbox ? lightbox.querySelector('figcaption') : null;
    const lightboxTriggers = Array.from(app.querySelectorAll('[data-docs-lightbox]'));
    const lightboxCloseControls = lightbox
        ? Array.from(lightbox.querySelectorAll('[data-docs-lightbox-close]'))
        : [];

    function closeMenu() {
        app.classList.remove('is-menu-open');
        menuButton.setAttribute('aria-expanded', 'false');
    }

    menuButton.addEventListener('click', function () {
        const open = app.classList.toggle('is-menu-open');
        menuButton.setAttribute('aria-expanded', String(open));
    });
    overlay.addEventListener('click', closeMenu);
    navLinks.forEach(function (link) {
        link.addEventListener('click', closeMenu);
    });

    function closeLightbox() {
        if (!lightbox) return;
        lightbox.hidden = true;
        document.body.classList.remove('docs-lightbox-open');
    }

    lightboxTriggers.forEach(function (trigger) {
        trigger.addEventListener('click', function () {
            if (!lightbox || !lightboxImage || !lightboxTitle) return;
            lightboxImage.src = trigger.dataset.image;
            lightboxImage.alt = trigger.dataset.title;
            lightboxTitle.textContent = trigger.dataset.title;
            lightbox.hidden = false;
            document.body.classList.add('docs-lightbox-open');
            lightbox.querySelector('.docs-lightbox-close').focus();
        });
    });
    lightboxCloseControls.forEach(function (control) {
        control.addEventListener('click', closeLightbox);
    });

    function normalize(value) {
        return window.LiveSearch.normalize(value);
    }

    function filterSections() {
        const query = normalize(searchInput.value);
        let found = 0;
        sections.forEach(function (section) {
            const haystack = normalize(section.textContent + ' ' + (section.dataset.searchTerms || ''));
            const visible = !query || haystack.includes(query);
            section.classList.toggle('docs-search-hidden', !visible);
            if (visible && query) found += 1;
        });
        searchStatus.textContent = query
            ? (found ? 'Найдено разделов: ' + found : 'Совпадений не найдено')
            : '';
        app.classList.toggle('is-searching', Boolean(query));
        updateActiveNav();
    }

    window.LiveSearch.bind(searchInput, filterSections);
    document.addEventListener('keydown', function (event) {
        // Ctrl+K belongs to the shared global palette, also on this page.
        if (event.key === 'Escape') {
            const globalSearch = document.getElementById('global-search-modal');
            if (event.defaultPrevented || (globalSearch && !globalSearch.hidden)) return;
            if (lightbox && !lightbox.hidden) {
                closeLightbox();
                return;
            }
            if (document.activeElement === searchInput && searchInput.value) {
                searchInput.value = '';
                filterSections();
            } else {
                closeMenu();
            }
        }
    });

    let lastActiveId = '';
    let navTicking = false;
    function updateActiveNav() {
        const visible = sections.filter(function (section) {
            return !section.classList.contains('docs-search-hidden') &&
                typeof section.getBoundingClientRect === 'function';
        });
        if (!visible.length) return;
        const threshold = 120;
        const scrollHeight = document.documentElement?.scrollHeight || 0;
        const viewportHeight = window.innerHeight || 0;
        let current = visible[0];
        if (scrollHeight && viewportHeight && viewportHeight + (window.scrollY || 0) >= scrollHeight - 4) {
            current = visible[visible.length - 1];
        } else {
            for (let i = 0; i < visible.length; i += 1) {
                if (visible[i].getBoundingClientRect().top <= threshold) {
                    current = visible[i];
                } else {
                    break;
                }
            }
        }
        const currentId = current.id;
        if (currentId === lastActiveId) return;
        lastActiveId = currentId;
        let activeLink = null;
        navLinks.forEach(function (link) {
            const isActive = link.getAttribute('href') === '#' + currentId;
            link.classList.toggle('active', isActive);
            if (isActive) activeLink = link;
        });
        // Scroll only the TOC container itself — never scrollIntoView(), which hijacks window scroll.
        if (activeLink && sidebar && window.innerWidth > 1080 && sidebar.scrollHeight > sidebar.clientHeight) {
            const linkTop = activeLink.offsetTop;
            const linkBottom = linkTop + activeLink.offsetHeight;
            if (linkTop < sidebar.scrollTop + 24) {
                sidebar.scrollTo({ top: Math.max(0, linkTop - 24), behavior: 'auto' });
            } else if (linkBottom > sidebar.scrollTop + sidebar.clientHeight - 24) {
                sidebar.scrollTo({ top: linkBottom - sidebar.clientHeight + 24, behavior: 'auto' });
            }
        }
    }
    function scheduleActiveNav() {
        if (navTicking) return;
        navTicking = true;
        window.requestAnimationFrame(function () {
            navTicking = false;
            updateActiveNav();
        });
    }
    window.addEventListener('scroll', scheduleActiveNav, { passive: true });
    updateActiveNav();

    app.querySelectorAll('[data-docs-tabs]').forEach(function (tabs) {
        const buttons = Array.from(tabs.querySelectorAll('[role="tab"]'));
        const panels = Array.from(tabs.querySelectorAll('[role="tabpanel"]'));
        buttons.forEach(function (button) {
            button.addEventListener('click', function () {
                buttons.forEach(function (item) {
                    item.setAttribute('aria-selected', String(item === button));
                });
                panels.forEach(function (panel) {
                    panel.hidden = panel.id !== button.getAttribute('aria-controls');
                });
            });
        });
    });

    const prefersReducedMotion = typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (!prefersReducedMotion) {
        app.querySelectorAll('.docs-details').forEach(function (details) {
            const summary = details.querySelector('summary');
            const content = details.querySelector(':scope > div');
            if (!summary || !content || typeof details.animate !== 'function') return;
            let heightAnim = null;
            let contentAnim = null;
            let isClosing = false;

            function stopAnimations() {
                if (heightAnim) { heightAnim.cancel(); heightAnim = null; }
                if (contentAnim) { contentAnim.cancel(); contentAnim = null; }
            }

            summary.addEventListener('click', function (event) {
                event.preventDefault();
                const borders = details.offsetHeight - details.clientHeight;
                const startHeight = details.offsetHeight;
                const opening = !details.open || isClosing;
                stopAnimations();

                if (opening) {
                    isClosing = false;
                    details.classList.remove('is-closing');
                    details.style.height = startHeight + 'px';
                    details.open = true;
                    window.requestAnimationFrame(function () {
                        const endHeight = summary.offsetHeight + content.offsetHeight + borders;
                        heightAnim = details.animate(
                            [{ height: startHeight + 'px' }, { height: endHeight + 'px' }],
                            { duration: 240, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
                        );
                        if (typeof content.animate === 'function') {
                            contentAnim = content.animate(
                                [
                                    { opacity: 0, transform: 'translateY(-4px)' },
                                    { opacity: 1, transform: 'translateY(0)' },
                                ],
                                { duration: 220, easing: 'ease-out' }
                            );
                        }
                        heightAnim.onfinish = function () {
                            details.style.height = '';
                            heightAnim = null;
                            contentAnim = null;
                        };
                    });
                } else {
                    isClosing = true;
                    details.classList.add('is-closing');
                    const endHeight = summary.offsetHeight + borders;
                    details.style.height = startHeight + 'px';
                    heightAnim = details.animate(
                        [{ height: startHeight + 'px' }, { height: endHeight + 'px' }],
                        { duration: 200, easing: 'cubic-bezier(0.4, 0, 0.2, 1)' }
                    );
                    if (typeof content.animate === 'function') {
                        contentAnim = content.animate(
                            [
                                { opacity: 1, transform: 'translateY(0)' },
                                { opacity: 0, transform: 'translateY(-4px)' },
                            ],
                            { duration: 160, easing: 'ease-in' }
                        );
                    }
                    heightAnim.onfinish = function () {
                        details.open = false;
                        isClosing = false;
                        details.classList.remove('is-closing');
                        details.style.height = '';
                        heightAnim = null;
                        contentAnim = null;
                    };
                }
            });
        });
    }

    function updateToTop() {
        toTop.classList.toggle('is-visible', window.scrollY > 700);
    }
    window.addEventListener('scroll', updateToTop, { passive: true });
    toTop.addEventListener('click', function () {
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });
    updateToTop();
})();
