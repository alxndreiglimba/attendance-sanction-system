const toast = document.getElementById("toast");
let currentAttendanceEventId = null;
let currentAttendanceSessionId = null;
let currentAccountPage = 1;
let currentSessionEventId = null;

function showToast(message) {
  toast.textContent = message;
  toast.classList.remove("hidden");
  setTimeout(() => toast.classList.add("hidden"), 2200);
}

function escapeHtml(value) {
  const element = document.createElement("span");
  element.textContent = value == null ? "" : String(value);
  return element.innerHTML;
}

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || "Request failed");
  }
  return data;
}

document.querySelectorAll(".tabs button").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach((item) => item.classList.remove("active"));
    button.classList.add("active");
    document.querySelectorAll(".panel").forEach((panel) => panel.classList.add("hidden"));
    document.getElementById("panel-" + button.dataset.tab).classList.remove("hidden");
    if (button.dataset.tab === "students") {
      Promise.all([loadEvents(), loadStats()])
        .then(() => loadStudents())
        .catch((error) => showToast(error.message));
    }
    if (button.dataset.tab === "accounts") {
      loadAccounts().catch((error) => showToast(error.message));
    }
    if (button.dataset.tab === "announcements") {
      loadAnnouncements().catch((error) => showToast(error.message));
    }
  });
});

async function loadStats() {
  const stats = await api("/api/stats");
  document.getElementById("stats").innerHTML = `
    <div class="stat"><span>Students</span><strong>${stats.students}</strong></div>
    <div class="stat"><span>Events</span><strong>${stats.events}</strong></div>
    <div class="stat"><span>Open sanctions</span><strong>${stats.unpaid}</strong></div>
    <div class="stat"><span>Unpaid total</span><strong>${Number(stats.unpaid_total).toFixed(2)}</strong></div>
  `;
}

async function loadWeather() {
  const details = document.getElementById("weather-details");
  if (!details) return;
  try {
    const weather = await api("/api/weather");
    details.textContent = `${weather.location}: ${weather.temperature}°C, feels like ${weather.feels_like}°C · humidity ${weather.humidity}% · wind ${weather.wind_speed} km/h`;
  } catch (error) {
    details.textContent = error.message;
  }
}

async function loadAnnouncements() {
  const list = document.getElementById("announcement-list");
  if (!list) return;
  const announcements = await api("/api/announcements");
  list.innerHTML = announcements.length
    ? announcements.map((item) => `
        <article class="item">
          <h3>${escapeHtml(item.title)}</h3>
          <p>${escapeHtml(item.body).replace(/\n/g, "<br>")}</p>
          <p class="meta">Posted by ${escapeHtml(item.author)} · ${escapeHtml(item.created_at)}</p>
        </article>
      `).join("")
    : "<p class='lede'>No announcements have been published.</p>";
}

async function loadStudents(eventId = document.getElementById("roster-event-select").value) {
  let students;
  const meta = document.getElementById("roster-event-meta");
  if (eventId) {
    const data = await api(`/api/events/${eventId}/attendance`);
    students = data.students.filter((student) => student.attendance_status);
    meta.textContent = `${students.length} student${students.length === 1 ? "" : "s"} recorded for ${data.event.title}.`;
  } else {
    students = await api("/api/students");
    meta.textContent = "Showing all students in the roster.";
  }
  document.getElementById("student-list").innerHTML = students.length
    ? students.map((student) => `
        <article class="item">
          <h3>${student.full_name}${student.attendance_status ? ` <span class="pill ${student.attendance_status}">${student.attendance_status}</span>` : ""}</h3>
          <p class="meta">${student.student_id} · ${student.course || "No course"}${student.marked_at ? ` · Recorded ${student.marked_at}` : ""}</p>
          <div class="actions">
            <button class="ghost small danger" data-del-student="${student.id}">Remove</button>
          </div>
        </article>
      `).join("")
    : eventId
      ? "<p class='lede'>No attendance has been recorded for this event yet.</p>"
      : "<p class='lede'>No students yet. Import a student list to add students to the roster.</p>";
}

async function loadAccounts(page = currentAccountPage) {
  const list = document.getElementById("account-list");
  if (!list) return;
  const query = document.getElementById("account-search").value.trim();
  const role = document.getElementById("account-role-filter").value;
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (role) params.set("role", role);
  params.set("page", String(page));
  const result = await api(`/api/accounts?${params.toString()}`);
  currentAccountPage = result.page;
  const accounts = result.accounts;
  list.innerHTML = accounts.length
    ? accounts.map((account) => `
        <article class="item account-item" data-account-row="${account.id}">
          <div class="account-row">
            <label>Username / student ID
              <input data-account-username value="${escapeHtml(account.username)}" />
            </label>
            <label>Full name
              <input data-account-name value="${escapeHtml(account.full_name)}" />
            </label>
            <label>Program / course
              <input data-account-course value="${escapeHtml(account.course)}" />
            </label>
            <label>Role
              <select data-account-role>
                ${["admin", "officer", "adviser", "student"].map((roleName) =>
                  `<option value="${roleName}" ${account.role === roleName ? "selected" : ""}>${roleName[0].toUpperCase()}${roleName.slice(1)}</option>`
                ).join("")}
              </select>
            </label>
          </div>
          <p class="meta">${account.is_active ? "Active" : "Pending approval"} · Created ${escapeHtml(account.created_at)}</p>
          <div class="actions">
            <button type="button" class="small" data-account-save="${account.id}">Save changes</button>
            <button type="button" class="ghost small" data-account-activation="${account.id}" data-active="${account.is_active ? "false" : "true"}">${account.is_active ? "Deactivate" : "Approve / activate"}</button>
            <button type="button" class="ghost small danger" data-account-delete="${account.id}">Delete account</button>
          </div>
        </article>
      `).join("")
    : "<p class='lede'>No accounts match your search.</p>";
  const pagination = document.getElementById("account-pagination");
  pagination.replaceChildren();
  const pageInfo = document.createElement("span");
  pageInfo.className = "meta";
  pageInfo.textContent = `${result.total} account${result.total === 1 ? "" : "s"} · Page ${result.page} of ${result.pages}`;
  const previous = document.createElement("button");
  previous.type = "button";
  previous.className = "ghost small";
  previous.textContent = "Previous";
  previous.disabled = result.page <= 1;
  previous.dataset.accountPage = String(result.page - 1);
  const next = document.createElement("button");
  next.type = "button";
  next.className = "ghost small";
  next.textContent = "Next";
  next.disabled = result.page >= result.pages;
  next.dataset.accountPage = String(result.page + 1);
  pagination.append(pageInfo, previous, next);
}

function updateRosterEventOptions(events) {
  const select = document.getElementById("roster-event-select");
  const selectedEventId = select.value;
  select.replaceChildren(new Option("All students", ""));
  events.forEach((event) => {
    select.add(new Option(`${event.title} · ${event.event_date}`, event.id));
  });
  if (events.some((event) => String(event.id) === selectedEventId)) {
    select.value = selectedEventId;
  } else {
    select.value = "";
  }
}

document.getElementById("roster-event-select").addEventListener("change", (event) => {
  loadStudents(event.currentTarget.value).catch((error) => showToast(error.message));
});

const accountSearch = document.getElementById("account-search");
if (accountSearch) {
  accountSearch.addEventListener("input", () => {
    loadAccounts(1).catch((error) => showToast(error.message));
  });
  document.getElementById("account-role-filter").addEventListener("change", () => {
    loadAccounts(1).catch((error) => showToast(error.message));
  });
  document.getElementById("refresh-accounts").addEventListener("click", () => {
    loadAccounts().catch((error) => showToast(error.message));
  });
  document.getElementById("account-create-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    try {
      await api("/api/accounts", {
        method: "POST",
        body: JSON.stringify(Object.fromEntries(new FormData(form))),
      });
      form.reset();
      showToast("Account created and activated");
      await loadAccounts();
    } catch (error) {
      showToast(error.message);
    }
  });
}

document.getElementById("student-import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  submitButton.disabled = true;
  try {
    const response = await fetch("/api/students/import", {
      method: "POST",
      body: new FormData(form),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || "Could not import student list.");
    }
    form.reset();
    document.getElementById("roster-event-select").value = "";
    showToast(`Import complete: ${data.added} added, ${data.updated} updated`);
    await Promise.all([loadStudents(), loadStats()]);
  } catch (error) {
    showToast(error.message);
  } finally {
    submitButton.disabled = false;
  }
});

async function loadEvents() {
  const events = await api("/api/events");
  updateRosterEventOptions(events);
  document.getElementById("event-list").innerHTML = events.length
    ? events.map((event) => `
        <article class="item">
          <h3>${escapeHtml(event.title)}</h3>
          <p class="meta">${escapeHtml(event.event_date)} · ${escapeHtml(event.location || "No location")} · Present ${event.present_count || 0} · Absent ${event.absent_count || 0}</p>
          ${event.sessions && event.sessions.length
            ? `<div class="session-list">${event.sessions.map((session) => `
                <article class="session-item">
                  <strong>${escapeHtml(session.session_name)}</strong>
                  <p class="meta">${escapeHtml(session.attendance_starts_at).replace("T", " ")} – ${escapeHtml(session.attendance_cutoff_at).replace("T", " ")} · Fine ${Number(session.fine_amount).toFixed(2)}</p>
                  <div class="actions">
                    <button type="button" class="small" data-open-event="${event.id}" data-session="${session.id}">Take attendance</button>
                    <a class="ghost small" href="/events/${event.id}/check-in?session_id=${session.id}" target="_blank" rel="noopener">Student check-in/out</a>
                      <button type="button" class="ghost small" data-finalize="${event.id}" data-session="${session.id}">Finalize &amp; apply fines</button>
                  </div>
                </article>`).join("")}</div>`
            : `<p class="meta">${event.attendance_starts_at && event.attendance_cutoff_at
                ? `Check-in: ${escapeHtml(event.attendance_starts_at).replace("T", " ")} – ${escapeHtml(event.attendance_cutoff_at).replace("T", " ")}`
                : "Student check-in is not scheduled."}</p>
               <div class="actions">
                 <button type="button" class="small" data-open-event="${event.id}">Take attendance</button>
                 ${event.attendance_starts_at ? `<a class="ghost small" href="/events/${event.id}/check-in" target="_blank" rel="noopener">Student check-in</a>` : ""}
               </div>`}
          <div class="actions">
            <a class="ghost small" href="/events/${event.id}/student-lookup" target="_blank" rel="noopener">Student look-up</a>
            <a class="ghost small" href="/reports/events/${event.id}" target="_blank" rel="noopener">Print report</a>
            <button type="button" class="ghost small" data-add-session="${event.id}">Add session</button>
            <button class="ghost small danger" data-del-event="${event.id}">Delete</button>
          </div>
        </article>
      `).join("")
    : "<p class='lede'>No events yet. Create one to start taking attendance.</p>";
}

async function loadSanctions() {
  const sanctions = await api("/api/sanctions");
  document.getElementById("sanction-list").innerHTML = sanctions.length
    ? sanctions.map((row) => `
        <article class="item">
          <h3>${escapeHtml(row.full_name)} <span class="pill ${escapeHtml(row.status)}">${escapeHtml(row.status)}</span></h3>
          <p class="meta">${escapeHtml(row.student_id)} missed ${escapeHtml(row.event_title)}${row.session_name ? ` · ${escapeHtml(row.session_name)}` : ""} on ${escapeHtml(row.event_date)}</p>
          <div class="amount-row">
            <input type="number" min="0" step="0.01" value="${Number(row.amount).toFixed(2)}" data-amount="${row.id}" />
            <input type="text" value="${escapeHtml(row.owner_note || "")}" placeholder="Owner note" data-note="${row.id}" />
            <button class="small" data-save-sanction="${row.id}">Save amount</button>
            ${row.status !== "paid" ? `<button class="small" data-pay-sanction="${row.id}">Mark paid</button>` : ""}
          </div>
        </article>
      `).join("")
    : "<p class='lede'>No sanctions. Mark a student absent on an event to create one.</p>";
}

async function openAttendance(eventId, sessionId = null) {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const data = await api("/api/events/" + eventId + "/attendance" + query);
  currentAttendanceEventId = eventId;
  currentAttendanceSessionId = data.session ? data.session.id : null;
  document.getElementById("attendance-box").classList.remove("hidden");
  document.getElementById("attendance-title").textContent =
    data.event.title + (data.session ? ` · ${data.session.session_name}` : "");
  document.getElementById("attendance-meta").textContent =
    data.event.event_date +
    (data.event.location ? " · " + data.event.location : "") +
    (data.session
      ? ` · Check-in ${data.session.attendance_starts_at.replace("T", " ")} – ${data.session.attendance_cutoff_at.replace("T", " ")}`
      : "");
  const checkedInCount = data.students.filter(
    (student) => student.attendance_status === "present"
  ).length;
  document.getElementById("attendance-count").textContent =
    `${checkedInCount} of ${data.students.length} students marked present`;
  document.getElementById("attendance-list").innerHTML = data.students.length
    ? data.students.map((student) => `
        <article class="item">
          <h3>${escapeHtml(student.full_name)} ${student.attendance_status ? `<span class="pill ${escapeHtml(student.attendance_status)}">${escapeHtml(student.attendance_status)}</span>` : ""}</h3>
          <p class="meta">${escapeHtml(student.student_id)} · ${escapeHtml(student.course || "No course")}${student.check_in_at ? ` · In ${escapeHtml(student.check_in_at)}` : ""}${student.check_out_at ? ` · Out ${escapeHtml(student.check_out_at)}` : ""}</p>
          <div class="actions">
            <button class="small" data-mark="${student.id}" data-event="${eventId}" data-session="${currentAttendanceSessionId || ""}" data-status="present">Present</button>
            <button class="small danger" data-mark="${student.id}" data-event="${eventId}" data-session="${currentAttendanceSessionId || ""}" data-status="absent">Absent / sanction</button>
          </div>
        </article>
      `).join("")
    : "<p class='lede'>There are no students in the roster yet. Import a student list from the Students tab to start taking attendance.</p>";
}

document.getElementById("event-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    await api("/api/events", {
      method: "POST",
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    form.reset();
    showToast("Event saved");
    await refresh();
  } catch (error) {
    showToast(error.message);
  }
});

const sessionForm = document.getElementById("session-form");
sessionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentSessionEventId) return;
  try {
    await api(`/api/events/${currentSessionEventId}/sessions`, {
      method: "POST",
      body: JSON.stringify(Object.fromEntries(new FormData(sessionForm))),
    });
    document.getElementById("session-form-box").classList.add("hidden");
    sessionForm.reset();
    showToast("Session added");
    await loadEvents();
  } catch (error) {
    showToast(error.message);
  }
});

const announcementForm = document.getElementById("announcement-form");
if (announcementForm) {
  announcementForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("/api/announcements", {
        method: "POST",
        body: JSON.stringify(Object.fromEntries(new FormData(announcementForm))),
      });
      announcementForm.reset();
      showToast("Announcement published");
      await loadAnnouncements();
    } catch (error) {
      showToast(error.message);
    }
  });
}

document.body.addEventListener("click", async (event) => {
  const target = event.target instanceof Element ? event.target.closest("button") : null;
  if (!target) return;
  try {
    if (target.dataset.delStudent) {
      await api("/api/students/" + target.dataset.delStudent, { method: "DELETE" });
      showToast("Student removed");
      await refresh();
    }
    if (target.dataset.delEvent) {
      await api("/api/events/" + target.dataset.delEvent, { method: "DELETE" });
      showToast("Event deleted");
      document.getElementById("attendance-box").classList.add("hidden");
      await refresh();
    }
    if (target.dataset.openEvent) {
      await openAttendance(target.dataset.openEvent, target.dataset.session || null);
    }
    if (target.dataset.addSession) {
      currentSessionEventId = target.dataset.addSession;
      document.getElementById("session-form-box").classList.remove("hidden");
      document.getElementById("session-form-box").scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (target.dataset.finalize) {
      const eventId = target.dataset.finalize;
      const sessionId = target.dataset.session;
      const result = await api(`/api/events/${eventId}/sessions/${sessionId}/finalize`, { method: "POST" });
      showToast(`Session finalized; ${result.newly_absent} students marked absent`);
      await refresh();
    }
    if (target.dataset.accountSave) {
      const row = target.closest("[data-account-row]");
      await api(`/api/accounts/${target.dataset.accountSave}`, {
        method: "PATCH",
        body: JSON.stringify({
          username: row.querySelector("[data-account-username]").value,
          full_name: row.querySelector("[data-account-name]").value,
          course: row.querySelector("[data-account-course]").value,
          role: row.querySelector("[data-account-role]").value,
        }),
      });
      showToast("Account updated");
      await loadAccounts();
    }
    if (target.dataset.accountActivation) {
      await api(`/api/accounts/${target.dataset.accountActivation}/activation`, {
        method: "POST",
        body: JSON.stringify({ is_active: target.dataset.active === "true" }),
      });
      showToast(target.dataset.active === "true" ? "Account approved" : "Account deactivated");
      await loadAccounts();
    }
    if (target.dataset.accountDelete) {
      await api(`/api/accounts/${target.dataset.accountDelete}`, { method: "DELETE" });
      showToast("Account deleted");
      await loadAccounts();
    }
    if (target.dataset.accountPage) {
      await loadAccounts(Number(target.dataset.accountPage));
    }
    if (target.id === "close-attendance") {
      document.getElementById("attendance-box").classList.add("hidden");
    }
    if (target.id === "cancel-session") {
      document.getElementById("session-form-box").classList.add("hidden");
      currentSessionEventId = null;
    }
    if (target.id === "refresh-attendance" && currentAttendanceEventId) {
      await openAttendance(currentAttendanceEventId, currentAttendanceSessionId);
    }
    if (target.dataset.mark) {
      await api("/api/events/" + target.dataset.event + "/attendance", {
        method: "POST",
        body: JSON.stringify({
          student_pk: Number(target.dataset.mark),
          status: target.dataset.status,
          session_id: target.dataset.session ? Number(target.dataset.session) : null,
        }),
      });
      showToast(target.dataset.status === "absent" ? "Marked absent — sanction created" : "Marked present");
      await openAttendance(target.dataset.event, target.dataset.session || null);
      await refresh();
    }
    if (target.dataset.saveSanction) {
      const id = target.dataset.saveSanction;
      const amount = document.querySelector(`[data-amount="${id}"]`).value;
      const owner_note = document.querySelector(`[data-note="${id}"]`).value;
      await api("/api/sanctions/" + id, {
        method: "POST",
        body: JSON.stringify({ amount, owner_note, status: "set" }),
      });
      showToast("Sanction amount saved");
      await refresh();
    }
    if (target.dataset.paySanction) {
      const id = target.dataset.paySanction;
      const amount = document.querySelector(`[data-amount="${id}"]`).value;
      await api("/api/sanctions/" + id, {
        method: "POST",
        body: JSON.stringify({ amount, status: "paid" }),
      });
      showToast("Marked as paid");
      await refresh();
    }
  } catch (error) {
    showToast(error.message);
  }
});

async function refresh() {
  await Promise.all([loadStats(), loadEvents(), loadSanctions(), loadWeather()]);
  await loadStudents();
}

refresh();
