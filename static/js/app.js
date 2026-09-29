// SAMS — client-side JavaScript

// Auto-refresh dashboard stats every 30 seconds
(function () {
    var statGrid = document.getElementById('stats-grid');
    if (!statGrid) return;

    function refreshStats() {
        fetch('/api/dashboard-stats', { credentials: 'same-origin' })
            .then(function (r) {
                if (!r.ok) throw new Error('Network error');
                return r.json();
            })
            .then(function (data) {
                Object.keys(data).forEach(function (key) {
                    var el = statGrid.querySelector('[data-stat="' + key + '"]');
                    if (el) {
                        // animate the change
                        var newVal = data[key];
                        if (el.textContent !== String(newVal)) {
                            el.textContent = newVal;
                            el.style.transition = 'color .3s';
                            el.style.color = 'var(--primary)';
                            setTimeout(function () { el.style.color = ''; }, 600);
                        }
                    }
                });
            })
            .catch(function () { /* silent fail — will retry next cycle */ });
    }

    setInterval(refreshStats, 30000);
})();

// Auto-dismiss flash messages after 5 seconds
(function () {
    var flashes = document.querySelectorAll('.flash');
    flashes.forEach(function (el) {
        setTimeout(function () {
            el.style.transition = 'opacity .4s';
            el.style.opacity = '0';
            setTimeout(function () { el.remove(); }, 400);
        }, 5000);
    });
})();
