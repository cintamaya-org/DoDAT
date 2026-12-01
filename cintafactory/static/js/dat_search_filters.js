(function () {
  function initSearchFilters() {
    var form = document.querySelector('.dat-search-page__form');
    if (!form || form.dataset.filtersInitialized === '1') {
      return;
    }
    form.dataset.filtersInitialized = '1';

    form.querySelectorAll('.dat-search-page__filter-option input[type="checkbox"]').forEach(function (checkbox) {
      var chip = checkbox.closest('.dat-search-page__filter-option');
      if (!chip) {
        return;
      }
      var updateChipState = function () {
        chip.classList.toggle('is-selected', checkbox.checked);
      };
      checkbox.addEventListener('change', updateChipState);
      updateChipState();
    });

    var toggle = form.querySelector('[data-search-dats-toggle]');
    var datFilters = form.querySelector('[data-search-dat-filters]');
    if (!toggle || !datFilters) {
      return;
    }
    function updateDatFilters() {
      datFilters.hidden = !toggle.checked;
      datFilters.disabled = !toggle.checked;
    }
    toggle.addEventListener('change', updateDatFilters);
    updateDatFilters();
  }

  document.addEventListener('DOMContentLoaded', initSearchFilters);
  document.addEventListener('turbolinks:load', initSearchFilters);
})();
