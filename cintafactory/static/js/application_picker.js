(function () {
  var MIN_QUERY_LENGTH = 1;
  var DEBOUNCE_MS = 220;
  var pickerCount = 0;

  function createElement(tagName, className, text) {
    var element = document.createElement(tagName);
    if (className) {
      element.className = className;
    }
    if (text !== undefined) {
      element.textContent = text;
    }
    return element;
  }

  function initRemoteChoicePicker(select) {
    if (select.__cintaRemoteChoicePickerInitialized) {
      return;
    }
    select.__cintaRemoteChoicePickerInitialized = true;

    var endpoint = select.dataset.remoteSelectUrl || "";
    if (!endpoint) {
      return;
    }
    var itemName = select.dataset.pickerName || "application";
    var itemPlural = select.dataset.pickerPlural || "applications";
    var itemBadge = select.dataset.pickerBadge || "Application";

    pickerCount += 1;
    var id = select.id || "application";
    var inputId = id + "_picker";
    var listId = inputId + "_results";
    var savedRequired = select.dataset.applicationPickerRequired;
    var originalRequired = savedRequired === undefined ? select.required : savedRequired === "true";
    select.dataset.applicationPickerRequired = String(originalRequired);
    var selectedOption = select.options[select.selectedIndex];
    var wrapper = select.previousElementSibling;
    var reusedWrapper = wrapper && wrapper.classList.contains("application-picker");
    var input;
    var clearButton;
    var results;
    var status;
    var content;
    var list;
    var messageNode;

    if (reusedWrapper) {
      input = wrapper.querySelector(".application-picker__input");
      clearButton = wrapper.querySelector(".application-picker__clear");
      results = wrapper.querySelector(".application-picker__results");
      status = results.querySelector('[role="status"]');
      content = results.querySelector("div");
      list = content.querySelector('[role="listbox"]');
      messageNode = content.querySelector(".topbar-search__results-empty");
    } else {
      input = document.createElement("input");
      input.type = "search";
      input.className = "application-picker__input";
      input.placeholder = select.dataset.remoteSelectPlaceholder || "Rechercher une application";
      input.autocomplete = "off";
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-autocomplete", "list");
      input.setAttribute("aria-haspopup", "listbox");
      input.setAttribute("aria-expanded", "false");
      input.setAttribute("aria-controls", listId);
      input.required = originalRequired;
      if (select.getAttribute("aria-describedby")) {
        input.setAttribute("aria-describedby", select.getAttribute("aria-describedby"));
      }
      if (select.value && selectedOption) {
        input.value = selectedOption.text;
      }

      wrapper = createElement("div", "application-picker");
      var control = createElement("div", "application-picker__control");
      var icon = createElement("i", "material-icons application-picker__icon", "search");
      icon.setAttribute("aria-hidden", "true");

      clearButton = createElement("button", "application-picker__clear");
      clearButton.type = "button";
      clearButton.setAttribute("aria-label", "Effacer la " + itemName + " sélectionnée");
      clearButton.appendChild(createElement("i", "material-icons", "close"));
      clearButton.querySelector("i").setAttribute("aria-hidden", "true");

      results = createElement("div", "application-picker__results topbar-search__results");
      results.id = listId + "_panel";
      results.hidden = true;
      status = createElement("p", "sr-only");
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      content = document.createElement("div");
      list = createElement("ul", "topbar-search__results-list");
      list.id = listId;
      list.setAttribute("role", "listbox");
      messageNode = createElement("p", "topbar-search__results-empty");
      messageNode.hidden = true;
      content.append(messageNode, list);
      results.append(status, content);

      control.append(icon, input, clearButton);
      wrapper.append(control, results);
      select.parentNode.insertBefore(wrapper, select);
    }

    clearButton.setAttribute("aria-label", "Effacer la " + itemName + " sélectionnée");
    input.id = inputId;
    input.required = originalRequired;
    if (select.value && selectedOption) {
      input.value = selectedOption.text;
    }
    clearButton.hidden = !input.value;

    select.classList.add("application-picker__native");
    select.setAttribute("aria-hidden", "true");
    select.tabIndex = -1;
    select.required = false;

    document.querySelectorAll("label[for]").forEach(function (label) {
      if (label.htmlFor === select.id) {
        label.htmlFor = inputId;
      }
    });

    var requestVersion = 0;
    var requestController = null;
    var debounceTimer = null;
    var activeIndex = -1;

    function setOpen(isOpen) {
      results.hidden = !isOpen;
      input.setAttribute("aria-expanded", String(isOpen));
      if (!isOpen) {
        activeIndex = -1;
        input.removeAttribute("aria-activedescendant");
      }
    }

    function cancelPendingRequest() {
      requestVersion += 1;
      window.clearTimeout(debounceTimer);
      debounceTimer = null;
      if (requestController) {
        requestController.abort();
        requestController = null;
      }
    }

    function updateValidity() {
      if (select.value) {
        input.setCustomValidity("");
      } else if (!input.value.trim() && !input.required) {
        input.setCustomValidity("");
      } else if (input.value.trim()) {
        input.setCustomValidity("Sélectionnez une " + itemName + " dans les résultats.");
      } else {
        input.setCustomValidity("Sélectionnez une " + itemName + ".");
      }
    }

    function renderMessage(text) {
      list.replaceChildren();
      list.removeAttribute("aria-hidden");
      messageNode.textContent = text;
      messageNode.hidden = false;
      status.textContent = text;
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
    }

    function renderLoading() {
      var skeletonItems = [];
      for (var index = 0; index < 3; index += 1) {
        var item = createElement("li", "topbar-search__skeleton-item");
        var main = createElement("span", "topbar-search__skeleton-main");
        var label = createElement("span", "cinta-skeleton cinta-skeleton--line topbar-search__skeleton-label");
        var subtitle = createElement("span", "cinta-skeleton cinta-skeleton--line topbar-search__skeleton-subtitle");
        main.append(label, subtitle);
        item.appendChild(main);
        item.appendChild(createElement("span", "cinta-skeleton topbar-search__skeleton-badge"));
        skeletonItems.push(item);
      }
      list.setAttribute("aria-hidden", "true");
      list.replaceChildren.apply(list, skeletonItems);
      messageNode.hidden = true;
      status.textContent = "Recherche en cours...";
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
    }

    function selectApplication(option) {
      var value = String(option.value || "");
      var label = String(option.label || "");
      var optionExists = Array.from(select.options).some(function (selectOption) {
        return selectOption.value === value;
      });
      if (!optionExists) {
        var priorPickerOption = select.querySelector("option[data-application-picker-option]");
        if (priorPickerOption) {
          priorPickerOption.remove();
        }
        var pickerOption = new Option(label, value, true, true);
        pickerOption.dataset.applicationPickerOption = "true";
        select.add(pickerOption);
      }
      select.value = value;
      input.value = label;
      clearButton.hidden = false;
      updateValidity();
      select.dispatchEvent(new Event("change", { bubbles: true }));
      cancelPendingRequest();
      setOpen(false);
      input.focus();
    }

    function setActiveOption(index) {
      var options = content.querySelectorAll('[role="option"]');
      if (!options.length) {
        return;
      }
      activeIndex = (index + options.length) % options.length;
      options.forEach(function (option, optionIndex) {
        var isActive = optionIndex === activeIndex;
        option.dataset.active = String(isActive);
        option.setAttribute("aria-selected", String(isActive));
      });
      input.setAttribute("aria-activedescendant", options[activeIndex].id);
    }

    function renderOptions(options, hasMore) {
      if (!options.length) {
        renderMessage("Aucune " + itemName + " trouvée.");
        return;
      }

      var optionItems = [];
      options.forEach(function (option, index) {
        var item = createElement("li", "topbar-search__result-item topbar-search__result-link application-picker__option");
        item.id = listId + "_option_" + pickerCount + "_" + index;
        item.tabIndex = -1;
        item.setAttribute("role", "option");
        item.setAttribute("aria-selected", "false");
        item.dataset.value = String(option.value || "");
        var main = createElement("span", "topbar-search__result-main");
        main.appendChild(createElement("span", "topbar-search__result-label", option.label || ""));
        item.append(main, createElement("span", "topbar-search__result-badge", itemBadge));
        item.addEventListener("mousedown", function (event) {
          event.preventDefault();
        });
        item.addEventListener("click", function () {
          selectApplication(option);
        });
        optionItems.push(item);
      });
      list.removeAttribute("aria-hidden");
      list.replaceChildren.apply(list, optionItems);
      messageNode.hidden = true;
      status.textContent = (options.length === 1
        ? "1 " + itemName + " trouvée."
        : options.length + " " + itemPlural + " trouvées.")
        + (hasMore ? " Affinez la recherche pour réduire les résultats." : "");
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
    }

    function fetchOptions(query) {
      var currentVersion = ++requestVersion;
      requestController = new AbortController();
      var controller = requestController;
      var params = new URLSearchParams();
      params.set("q", query);
      fetch(endpoint + "?" + params.toString(), {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("application-search-failed");
          }
          return response.json();
        })
        .then(function (payload) {
          if (currentVersion !== requestVersion) {
            return;
          }
          requestController = null;
          renderOptions(payload.options || [], Boolean(payload.has_more));
        })
        .catch(function (error) {
          if (currentVersion !== requestVersion || (error && error.name === "AbortError")) {
            return;
          }
          requestController = null;
          renderMessage("Impossible de charger les " + itemPlural + ".");
        });
    }

    function searchInput() {
      cancelPendingRequest();
      var query = input.value.trim();
      clearButton.hidden = !input.value;
      if (!query) {
        setOpen(true);
        renderMessage("Saisissez au moins " + MIN_QUERY_LENGTH + " caractère pour rechercher une " + itemName + ".");
        updateValidity();
        return;
      }
      updateValidity();
      setOpen(true);
      if (query.length < MIN_QUERY_LENGTH) {
        renderMessage("Saisissez au moins " + MIN_QUERY_LENGTH + " caractère pour rechercher une " + itemName + ".");
        return;
      }
      renderLoading();
      debounceTimer = window.setTimeout(function () {
        fetchOptions(query);
      }, DEBOUNCE_MS);
    }

    input.addEventListener("input", function () {
      if (select.value) {
        select.value = "";
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
      searchInput();
    });
    input.addEventListener("focus", function () {
      if (!select.value) {
        searchInput();
      }
    });
    input.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown" && !results.hidden) {
        event.preventDefault();
        setActiveOption(activeIndex + 1);
      } else if (event.key === "ArrowUp" && !results.hidden) {
        event.preventDefault();
        var options = content.querySelectorAll('[role="option"]');
        setActiveOption(activeIndex <= 0 ? options.length - 1 : activeIndex - 1);
      } else if (event.key === "Enter" && !results.hidden && activeIndex >= 0) {
        event.preventDefault();
        var activeOption = content.querySelectorAll('[role="option"]')[activeIndex];
        if (activeOption) {
          activeOption.click();
        }
      } else if (event.key === "Escape" && !results.hidden) {
        event.preventDefault();
        cancelPendingRequest();
        setOpen(false);
      }
    });
    clearButton.addEventListener("click", function () {
      select.value = "";
      select.dispatchEvent(new Event("change", { bubbles: true }));
      input.value = "";
      clearButton.hidden = true;
      updateValidity();
      cancelPendingRequest();
      setOpen(false);
      input.focus();
    });
    document.addEventListener("click", function (event) {
      if (!wrapper.contains(event.target)) {
        cancelPendingRequest();
        setOpen(false);
      }
    });

    updateValidity();
  }

  function initRemoteChoicePickers() {
    document.querySelectorAll('select[data-application-picker="true"], select[data-custom-picker="true"]')
      .forEach(initRemoteChoicePicker);
  }

  document.addEventListener("DOMContentLoaded", initRemoteChoicePickers);
  document.addEventListener("turbolinks:load", initRemoteChoicePickers);
})();
