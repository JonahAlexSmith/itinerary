// Behaviour for the add/edit place form (templates/_item_form.html), on its own page
// or inside the panel over the map. Call initItemForm(formElement).
function initItemForm(form) {
  const field = n => form.querySelector(`[name="${n}"]`);

  // Nights only applies to accommodation.
  const cat = field("category");
  const nights = form.querySelector(".nights-field");
  const sync = () => { nights.hidden = cat.value !== "accommodation"; };
  cat.addEventListener("change", sync);
  sync();

  // Time pickers can't always be emptied by hand: the ✕ button clears the fixed time.
  form.querySelectorAll("[data-clear-time]").forEach(btn => btn.addEventListener("click", () => {
    const input = btn.parentElement.querySelector("input");
    input.value = "";
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }));

  // Place search: picking a result fills in the name, address, link and coordinates.
  const q = form.querySelector(".place-search");
  const list = form.querySelector(".search-results");
  const note = text => {
    const li = document.createElement("li");
    li.className = "muted"; li.textContent = text; list.appendChild(li);
  };
  async function search() {
    if (!q.value.trim()) return;
    list.hidden = false; list.innerHTML = '<li class="muted">Searching…</li>';
    let resp, data;
    try {
      resp = await fetch(`/api/search?trip_id=${form.dataset.tripId}&q=${encodeURIComponent(q.value)}`);
      data = await resp.json();
    } catch (err) {
      list.innerHTML = ""; return note("Search failed.");
    }
    list.innerHTML = "";
    if (!resp.ok) return note(data.error || "Search failed.");
    if (!data.results.length) return note("No results.");
    data.results.forEach(r => {
      const li = document.createElement("li");
      const b = document.createElement("button"); b.type = "button";
      const name = document.createElement("strong");
      name.textContent = r.name + (r.rating ? `  ★ ${r.rating}` : "");
      const meta = document.createElement("span"); meta.className = "muted";
      meta.textContent = [r.type, r.address].filter(Boolean).join(" · ");
      b.append(name, meta);
      b.addEventListener("click", () => {
        field("title").value = r.name || "";
        field("address").value = r.address || "";
        field("maps_url").value = r.maps_url || "";
        field("lat").value = r.lat; field("lng").value = r.lng;
        list.hidden = true; q.value = "";
      });
      li.appendChild(b); list.appendChild(li);
    });
  }
  form.querySelector(".place-search-btn").addEventListener("click", search);
  q.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); search(); } });
  return {
    focusSearch: () => q.focus(),
    focusField: name => { const el = field(name); if (el) { el.focus(); el.select?.(); } },
  };
}
