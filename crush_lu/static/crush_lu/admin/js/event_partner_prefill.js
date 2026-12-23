/**
 * Event admin: choosing a partner fills in the venue name, address, canton
 * and map pin from the partner record.
 *
 * Anything typed by hand is only replaced after a confirmation. Values this
 * script filled in itself are replaced silently when the partner changes.
 */
(function () {
    "use strict";

    var FIELDS = {
        location: "Location",
        address_street: "Street",
        address_number: "House number",
        address_postcode: "Postcode",
        address_town: "Town",
        canton: "Canton",
        latitude: "Latitude",
        longitude: "Longitude"
    };
    var NUMERIC = { latitude: true, longitude: true };

    function input(name) {
        return document.getElementById("id_" + name);
    }

    function sameValue(name, a, b) {
        if (NUMERIC[name] && a !== "" && b !== "") {
            return Number(a) === Number(b);
        }
        return a.trim() === b.trim();
    }

    function init() {
        var select = input("partner");
        var url = select && select.getAttribute("data-prefill-url");
        if (!url || !window.django || !window.django.jQuery) return;

        var filled = {}; // field name -> value this script last wrote
        var latest = 0; // ignores a slow answer for a partner no longer chosen

        var status = document.createElement("p");
        status.className = "help";
        status.setAttribute("role", "status");
        var row = select.closest(".form-row") || select.parentNode;
        row.appendChild(status);

        function apply(values) {
            var names = Object.keys(FIELDS).filter(input);
            var conflicts = names.filter(function (name) {
                var current = input(name).value;
                return (
                    current !== "" &&
                    values[name] !== "" &&
                    !sameValue(name, current, values[name]) &&
                    !(name in filled && sameValue(name, current, filled[name]))
                );
            });
            if (
                conflicts.length &&
                !window.confirm(
                    "Replace the venue details already on this event with the " +
                        "partner's?\n\n" +
                        conflicts
                            .map(function (name) {
                                return (
                                    FIELDS[name] + ": " + input(name).value +
                                    " → " + values[name]
                                );
                            })
                            .join("\n")
                )
            ) {
                status.textContent = "Venue details left as they were.";
                return;
            }

            names.forEach(function (name) {
                var field = input(name);
                var ours = name in filled && sameValue(name, field.value, filled[name]);
                // A field the partner does not know is emptied only when the
                // old value belongs to another venue: never mix two addresses.
                if (values[name] === "" && !conflicts.length && !ours) return;
                if (!sameValue(name, field.value, values[name])) {
                    field.value = values[name];
                    field.dispatchEvent(new Event("change", { bubbles: true }));
                }
                filled[name] = field.value;
            });

            var missing = names.filter(function (name) {
                return input(name).value === "";
            });
            status.textContent = missing.length
                ? "Filled in from the partner. Still empty, because the partner " +
                  "record does not have it: " +
                  missing
                      .map(function (name) {
                          return FIELDS[name];
                      })
                      .join(", ") +
                  "."
                : "Venue details filled in from the partner.";
        }

        // select2 announces its changes through jQuery only.
        window.django.jQuery(select).on("change", function () {
            var request = ++latest;
            status.textContent = "";
            if (!select.value) return;
            fetch(url + "?partner=" + encodeURIComponent(select.value), {
                credentials: "same-origin",
                headers: { Accept: "application/json" }
            })
                .then(function (response) {
                    if (!response.ok) throw new Error(response.status);
                    return response.json();
                })
                .then(function (data) {
                    if (request !== latest) return;
                    var values = {};
                    Object.keys(FIELDS).forEach(function (name) {
                        var value = data.fields[name];
                        values[name] =
                            value === null || value === undefined ? "" : String(value);
                    });
                    apply(values);
                })
                .catch(function () {
                    if (request !== latest) return;
                    status.textContent =
                        "Could not load the partner's venue details. Please fill them in by hand.";
                });
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();
