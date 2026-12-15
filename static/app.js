const toast = document.getElementById("toast");
const isAdmin = document.body.dataset.role === "admin";
const canReviewAdviserRequests = ["admin", "officer"].includes(document.body.dataset.role);
let currentAttendanceEventId = null;
let currentAttendanceSessionId = null;
let currentAccountPage = 1;
let currentSessionEventId = null;
let currentRosterPage = 1;
let currentRosterPageSize = 25;
let rosterSearchTimer = null;
let toastTimeout = null;
let cachedEvents = [];
let activeOfficers = [];

function showToast(message) {
  toast.textContent = message;
  toast.classList.remove("hidden");
  window.clearTimeout(toastTimeout);
  toastTimeout = window.setTimeout(() => toast.classList.add("hidden"), 5000);
}

function escapeHtml(value) {
  const element = document.createElement("span");
  element.textContent = value == null ? "" : String(value);
  return element.innerHTML;
}

function ensureStudentInfoQrPanel() {
  let panel = document.getElementById("student-info-qr-panel");
  if (panel) return panel;

  panel = document.createElement("section");
  panel.id = "student-info-qr-panel";
  panel.className = "card student-qr-panel hidden";
  panel.setAttribute("aria-live", "polite");

  const header = document.createElement("div");
  header.className = "row-between";
  const heading = document.createElement("div");
  const eyebrow = document.createElement("p");
  eyebrow.className = "eyebrow";
  eyebrow.textContent = "Shared student information QR";
  const title = document.createElement("h2");
  title.id = "student-info-qr-title";
  title.textContent = "Student information";
  heading.append(eyebrow, title);

  const actions = document.createElement("div");
  actions.className = "actions";
  const printButton = document.createElement("button");
  printButton.type = "button";
  printButton.className = "small";
  printButton.id = "print-student-info-qr";
  printButton.textContent = "Print QR";
  const closeButton = document.createElement("button");
  closeButton.type = "button";
  closeButton.className = "ghost small";
  closeButton.id = "close-student-info-qr";
  closeButton.textContent = "Close";
  actions.append(printButton, closeButton);
  header.append(heading, actions);

  const image = document.createElement("img");
  image.id = "student-info-qr-image";
  image.className = "student-qr-image";
  image.alt = "QR code for the public student information page";
  const description = document.createElement("p");
  description.className = "lede";
  description.textContent =
    "Students can scan this shared code to view announcements and upcoming events. They can sign in to see their own attendance records.";
  const recordLink = document.createElement("a");
  recordLink.id = "student-info-qr-link";
  recordLink.className = "ghost small";
  recordLink.href = "/student-information";
  recordLink.textContent = "Open student information page";

  panel.append(header, image, description, recordLink);
  document.body.append(panel);
  return panel;
}

async function api(url, options = {}) {
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
  const headers = {
    "Content-Type": "application/json",
    ...(csrfToken ? { "X-CSRF-Token": csrfToken } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(url, {
    ...options,
    headers,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || (response.status >= 500
      ? "The server could not complete this request. Please try again or contact an administrator."
      : `Request failed (${response.status}).`));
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
    if (button.dataset.tab === "adviser-requests") {
      loadAdviserCorrectionRequests().catch((error) => showToast(error.message));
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

async function loadStudents(eventId = document.getElementById("roster-event-select")?.value || "", page = currentRosterPage) {
  const meta = document.getElementById("roster-event-meta");
  const container = document.getElementById("student-list");
  const pagination = document.getElementById("roster-pagination");
  if (!container || !pagination) return;

  let students = [];
  let total = 0;
  let pages = 1;

  if (eventId) {
    const data = await api(`/api/events/${eventId}/attendance`);
    students = data.students.filter((student) => student.attendance_status);
    const query = document.getElementById("roster-search")?.value.trim().toLowerCase() || "";
    const course = document.getElementById("roster-course-filter")?.value || "";
    const institute = document.getElementById("roster-institute-filter")?.value.trim().toLowerCase() || "";
    students = students.filter((student) => {
      const matchesQuery = !query ||
        `${student.student_id} ${student.full_name}`.toLowerCase().includes(query);
      const matchesCourse = !course || (student.course || "") === course;
      const matchesInstitute = !institute || (student.institute || "").toLowerCase().includes(institute);
      return matchesQuery && matchesCourse && matchesInstitute;
    });
    total = students.length;
    pages = Math.max(1, Math.ceil(total / currentRosterPageSize));
    currentRosterPage = Math.min(page, pages);
    students = students.slice((currentRosterPage - 1) * currentRosterPageSize, currentRosterPage * currentRosterPageSize);
    meta.textContent = `${total} student${total === 1 ? "" : "s"} recorded for ${data.event.title}.`;
  } else {
    const params = new URLSearchParams();
    params.set("page", String(page));
    params.set("page_size", String(currentRosterPageSize));
    const query = document.getElementById("roster-search")?.value.trim() || "";
    const course = document.getElementById("roster-course-filter")?.value || "";
    const institute = document.getElementById("roster-institute-filter")?.value.trim() || "";
    if (query) params.set("q", query);
    if (course) params.set("course", course);
    if (institute) params.set("institute", institute);
    const result = await api(`/api/students?${params.toString()}`);
    students = result.students;
    total = result.total;
    pages = result.pages;
    currentRosterPage = result.page;
    meta.textContent = `${total} student${total === 1 ? "" : "s"} in the roster.`;
  }

  container.innerHTML = students.length
    ? `<div class="table-wrap"><table>
        <thead>
          <tr>
            <th scope="col">Student</th>
            <th scope="col">Student ID</th>
            <th scope="col">Program</th>
            <th scope="col">Institute</th>
            <th scope="col">Sex</th>
            <th scope="col">Attendance</th>
            ${isAdmin ? "<th scope='col'>Action</th>" : ""}
          </tr>
        </thead>
        <tbody>
          ${students.map((student) => `
            <tr>
              <td><span class="roster-name">${escapeHtml(student.full_name)}</span></td>
              <td>${escapeHtml(student.student_id)}</td>
              <td>${student.course ? `<span class="pill">${escapeHtml(student.course)}</span>` : '<span class="meta">Not assigned</span>'}</td>
              <td>${escapeHtml(student.institute || "-")}</td>
              <td>${escapeHtml(student.sex ? student.sex[0].toUpperCase() + student.sex.slice(1) : "-")}</td>
              <td>${student.attendance_status ? `<span class="pill ${student.attendance_status}">${escapeHtml(student.attendance_status)}</span>${student.marked_at ? `<span class="meta"><br>${escapeHtml(student.marked_at)}</span>` : ""}` : '<span class="meta">No record</span>'}</td>
              ${isAdmin ? `<td><button type="button" class="ghost small danger" data-del-student="${student.id}" aria-label="Remove ${escapeHtml(student.full_name)}">Remove</button></td>` : ""}
            </tr>
          `).join("")}
        </tbody>
      </table></div>`
    : eventId
      ? "<p class='lede'>No attendance has been recorded for this event yet.</p>"
      : "<p class='lede'>No students yet. Import a student list to add students to the roster.</p>";

  pagination.innerHTML = `
    <span class="meta">${total} result${total === 1 ? "" : "s"} · Page ${currentRosterPage} of ${pages}</span>
    <button type="button" class="ghost small" data-roster-page="${Math.max(1, currentRosterPage - 1)}" ${currentRosterPage <= 1 ? "disabled" : ""}>Previous</button>
    <button type="button" class="ghost small" data-roster-page="${Math.min(pages, currentRosterPage + 1)}" ${currentRosterPage >= pages ? "disabled" : ""}>Next</button>
  `;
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
              <select data-account-role data-original-role="${escapeHtml(account.role)}">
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
  currentRosterPage = 1;
  loadStudents(event.currentTarget.value).catch((error) => showToast(error.message));
});

const rosterSearch = document.getElementById("roster-search");
if (rosterSearch) {
  rosterSearch.addEventListener("input", () => {
    currentRosterPage = 1;
    window.clearTimeout(rosterSearchTimer);
    rosterSearchTimer = window.setTimeout(() => {
      loadStudents(document.getElementById("roster-event-select").value, 1)
        .catch((error) => showToast(error.message));
    }, 250);
  });
}

document.getElementById("roster-course-filter").addEventListener("change", () => {
  currentRosterPage = 1;
  loadStudents(document.getElementById("roster-event-select").value, 1)
    .catch((error) => showToast(error.message));
});

document.getElementById("roster-institute-filter").addEventListener("input", () => {
  currentRosterPage = 1;
  window.clearTimeout(rosterSearchTimer);
  rosterSearchTimer = window.setTimeout(() => {
    loadStudents(document.getElementById("roster-event-select").value, 1)
      .catch((error) => showToast(error.message));
  }, 250);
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

const studentImportForm = document.getElementById("student-import-form");
if (studentImportForm) {
  studentImportForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const submitButton = form.querySelector('button[type="submit"]');
    const status = document.getElementById("student-import-status");
    submitButton.disabled = true;
    status.className = "banner";
    status.classList.remove("hidden", "error", "success");
    status.textContent = "Importing student workbook…";
    try {
      const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
      const formData = new FormData(form);
      if (csrfToken) formData.set("csrf_token", csrfToken);
      const response = await fetch("/api/students/import", {
        method: "POST",
        headers: csrfToken ? { "X-CSRF-Token": csrfToken } : {},
        body: formData,
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.error || "Could not import student list.");
      }
      form.reset();
      document.getElementById("student-import-filename").textContent = "Choose a file or drop it here";
      status.className = "banner success";
      status.textContent = `Import complete: ${data.imported} processed — ${data.added} added, ${data.updated} updated.`;
      document.getElementById("roster-event-select").value = "";
      currentRosterPage = 1;
      await Promise.all([loadStudents(), loadStats()]);
    } catch (error) {
      status.className = "banner error";
      status.textContent = error.message;
    } finally {
      submitButton.disabled = false;
    }
  });

  const studentImportFile = document.getElementById("student-import-file");
  const studentImportFilename = document.getElementById("student-import-filename");
  const studentImportDropzone = document.getElementById("student-import-dropzone");

  function setSelectedWorkbook(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".xlsx")) {
      document.getElementById("student-import-status").className = "banner error";
      document.getElementById("student-import-status").textContent = "Please choose an Excel .xlsx workbook.";
      studentImportFile.value = "";
      studentImportFilename.textContent = "Choose a file or drop it here";
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      document.getElementById("student-import-status").className = "banner error";
      document.getElementById("student-import-status").textContent = "The workbook must be 10 MB or smaller.";
      studentImportFile.value = "";
      studentImportFilename.textContent = "Choose a file or drop it here";
      return;
    }
    document.getElementById("student-import-status").className = "banner hidden";
    studentImportFilename.textContent = `${file.name} · ${Math.max(1, Math.ceil(file.size / 1024))} KB`;
  }

  studentImportFile.addEventListener("change", () => setSelectedWorkbook(studentImportFile.files[0]));
  ["dragenter", "dragover"].forEach((type) => {
    studentImportDropzone.addEventListener(type, (event) => {
      event.preventDefault();
      studentImportDropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((type) => {
    studentImportDropzone.addEventListener(type, (event) => {
      event.preventDefault();
      studentImportDropzone.classList.remove("dragover");
    });
  });
  studentImportDropzone.addEventListener("drop", (event) => {
    const file = event.dataTransfer?.files?.[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    studentImportFile.files = transfer.files;
    setSelectedWorkbook(file);
  });
}

function getScheduleState(schedule, now = new Date()) {
  if (schedule.finalized_at) return "finalized";
  const startsAt = schedule.attendance_starts_at ? new Date(schedule.attendance_starts_at) : null;
  const cutoffAt = schedule.attendance_cutoff_at ? new Date(schedule.attendance_cutoff_at) : null;
  if (!startsAt || !cutoffAt || Number.isNaN(startsAt.getTime()) || Number.isNaN(cutoffAt.getTime())) {
    return "unscheduled";
  }
  if (now < startsAt) return "upcoming";
  if (now < cutoffAt) return "open";
  return "needs-finalization";
}

function getEventState(event) {
  const schedules = event.sessions?.length
    ? event.sessions
    : event.attendance_starts_at && event.attendance_cutoff_at
      ? [event]
      : [];
  if (!schedules.length) return "unscheduled";
  const states = schedules.map((schedule) => getScheduleState(schedule));
  if (states.every((state) => state === "finalized")) return "finalized";
  if (states.includes("needs-finalization")) return "needs-finalization";
  if (states.includes("open")) return "open";
  if (states.includes("upcoming")) return "upcoming";
  return "unscheduled";
}

const eventStateLabels = {
  upcoming: "Upcoming",
  open: "Attendance open",
  "needs-finalization": "Needs finalization",
  finalized: "Finalized",
  unscheduled: "Unscheduled",
};

function renderEvents() {
  const search = document.getElementById("event-search")?.value.trim().toLowerCase() || "";
  const selectedState = document.getElementById("event-status-filter")?.value || "";
  const selectedDate = document.getElementById("event-date-filter")?.value || "";
  const matchingEvents = cachedEvents.filter((event) => {
    const matchesText = !search ||
      `${event.title} ${event.location || ""}`.toLowerCase().includes(search);
    return matchesText &&
      (!selectedState || getEventState(event) === selectedState) &&
      (!selectedDate || event.event_date === selectedDate);
  });
  const list = document.getElementById("event-list");
  list.innerHTML = matchingEvents.length
    ? matchingEvents.map((event) => {
        const eventState = getEventState(event);
        const statusPill = `<span class="pill event-status ${eventState}">${eventStateLabels[eventState]}</span>`;
        const assignment = isAdmin
          ? `<p class="meta">Assigned to ${escapeHtml(event.assigned_officer_name || "No Officer · shared")}</p>`
          : "";
        const assignmentControl = isAdmin
          ? `<div class="event-assignment">
               <label>Officer
                 <select data-event-officer="${event.id}">
                   <option value="">Unassigned · shared</option>
                   ${activeOfficers.map((officer) => `
                     <option value="${officer.id}" ${String(event.assigned_officer_id || "") === String(officer.id) ? "selected" : ""}>
                       ${escapeHtml(officer.full_name || officer.username)}
                     </option>
                   `).join("")}
                 </select>
               </label>
               <button type="button" class="ghost small" data-assign-event="${event.id}">Save assignment</button>
             </div>`
          : "";
        const scheduleCards = event.sessions && event.sessions.length
          ? `<div class="session-list">${event.sessions.map((schedule) => {
              const state = getScheduleState(schedule);
              const canTakeAttendance = !["upcoming", "finalized"].includes(state);
              const checkInLink = state === "open"
                ? `<a class="ghost small" href="/events/${event.id}/check-in?session_id=${schedule.id}" target="_blank" rel="noopener">Student check-in/out</a>`
                : `<button type="button" class="ghost small" disabled title="Student check-in is available only during the scheduled window.">Check-in ${state === "upcoming" ? "not open" : "closed"}</button>`;
              const finalizeButton = state === "finalized"
                ? `<button type="button" class="ghost small" disabled>Finalized</button>`
                : `<button type="button" class="ghost small" data-finalize="${event.id}" data-session="${schedule.id}" ${state !== "needs-finalization" ? "disabled title='Available after the attendance cutoff.'" : ""}>Finalize &amp; apply fines</button>`;
              return `<article class="session-item">
                <div class="row-between"><strong>${escapeHtml(schedule.session_name)}</strong><span class="pill event-status ${state}">${eventStateLabels[state]}</span></div>
                <p class="meta">${escapeHtml(schedule.attendance_starts_at || "Not scheduled").replace("T", " ")} – ${escapeHtml(schedule.attendance_cutoff_at || "Not scheduled").replace("T", " ")} · Fine ${Number(schedule.fine_amount).toFixed(2)}</p>
                <p class="meta">${schedule.recorded_count || 0}/${schedule.roster_count || 0} recorded · ${schedule.present_count || 0} present · ${schedule.absent_count || 0} absent</p>
                <div class="actions">
                  <button type="button" class="small" data-open-event="${event.id}" data-session="${schedule.id}" ${canTakeAttendance ? "" : "disabled"}>Take attendance</button>
                  ${checkInLink}
                  ${finalizeButton}
                </div>
              </article>`;
            }).join("")}</div>`
          : `<p class="meta">${event.attendance_starts_at && event.attendance_cutoff_at
              ? `Check-in: ${escapeHtml(event.attendance_starts_at).replace("T", " ")} – ${escapeHtml(event.attendance_cutoff_at).replace("T", " ")}`
              : "Student check-in is not scheduled."}</p>
             <div class="actions">
               <button type="button" class="small" data-open-event="${event.id}" ${["upcoming", "finalized"].includes(getScheduleState(event)) ? "disabled" : ""}>Take attendance</button>
               ${getScheduleState(event) === "open" ? `<a class="ghost small" href="/events/${event.id}/check-in" target="_blank" rel="noopener">Student check-in</a>` : ""}
             </div>`;
        return `<article class="item">
          <div class="row-between"><h3>${escapeHtml(event.title)}</h3>${statusPill}</div>
          <p class="meta">${escapeHtml(event.event_date)} · ${escapeHtml(event.location || "No location")} · Present ${event.present_count || 0} · Absent ${event.absent_count || 0}</p>
          ${assignment}
          ${scheduleCards}
          <div class="actions">
            <a class="ghost small" href="/events/${event.id}/student-lookup" target="_blank" rel="noopener">Student look-up</a>
            <a class="ghost small" href="/reports/events/${event.id}" target="_blank" rel="noopener">Print report</a>
            <button type="button" class="ghost small" data-add-session="${event.id}" ${eventState === "finalized" ? "disabled title='All event sessions are finalized.'" : ""}>Add session</button>
            ${isAdmin ? `<button type="button" class="ghost small danger" data-del-event="${event.id}">Delete</button>` : ""}
          </div>
          ${assignmentControl}
        </article>`;
      }).join("")
    : cachedEvents.length
      ? "<p class='lede'>No events match those filters.</p>"
      : "<p class='lede'>No events yet. Create one to start taking attendance.</p>";
}

async function loadOfficers() {
  if (!isAdmin) return;
  activeOfficers = await api("/api/officers");
  const select = document.getElementById("event-officer");
  if (select) {
    select.replaceChildren(new Option("Unassigned · shared with Officers", ""));
    activeOfficers.forEach((officer) => {
      select.add(new Option(officer.full_name || officer.username, officer.id));
    });
  }
  renderEvents();
}

async function loadEvents() {
  cachedEvents = await api("/api/events");
  updateRosterEventOptions(cachedEvents);
  renderEvents();
}

document.getElementById("event-search").addEventListener("input", renderEvents);
document.getElementById("event-status-filter").addEventListener("change", renderEvents);
document.getElementById("event-date-filter").addEventListener("change", renderEvents);
window.setInterval(renderEvents, 60000);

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

async function loadAdviserCorrectionRequests() {
  if (!canReviewAdviserRequests) return;
  const status = document.getElementById("adviser-request-status").value;
  const requests = await api(`/api/adviser/correction-requests?status=${encodeURIComponent(status)}`);
  const list = document.getElementById("adviser-request-list");
  list.innerHTML = requests.length
    ? requests.map((request) => `
        <article class="item">
          <div class="row-between">
            <h3>${escapeHtml(request.student_name)} · ${escapeHtml(request.event_title)}</h3>
            <span class="pill ${escapeHtml(request.status)}">${escapeHtml(request.status)}</span>
          </div>
          <p class="meta">${escapeHtml(request.student_id)} · ${escapeHtml(request.event_date)}${request.session_name ? ` · ${escapeHtml(request.session_name)}` : ""} · Requested by ${escapeHtml(request.requester_name)}</p>
          <p class="meta">Recorded status: ${escapeHtml(request.current_status || "Not recorded")} · Adviser requested: ${escapeHtml(request.requested_status)}</p>
          <p>${escapeHtml(request.reason)}</p>
          ${request.reviewer_note ? `<p class="meta">Review note: ${escapeHtml(request.reviewer_note)}</p>` : ""}
          ${request.status === "pending" ? `
            <form class="adviser-review-form" data-review-request="${Number(request.id)}">
              <label>Review note
                <textarea name="reviewer_note" minlength="3" maxlength="2000" rows="2" required placeholder="Record what you checked or why this was dismissed"></textarea>
              </label>
              <div class="actions">
                <button type="submit" name="status" value="reviewed" class="small">Mark reviewed</button>
                <button type="submit" name="status" value="dismissed" class="small ghost">Dismiss request</button>
              </div>
            </form>
          ` : ""}
        </article>
      `).join("")
    : "<p class='lede'>No Adviser review requests match this status.</p>";
}

const adviserRequestList = document.getElementById("adviser-request-list");
if (adviserRequestList) {
  adviserRequestList.addEventListener("submit", async (event) => {
    if (!(event.target instanceof HTMLFormElement) || !event.target.matches(".adviser-review-form")) return;
    event.preventDefault();
    const form = event.target;
    const button = event.submitter;
    if (!button) return;
    button.disabled = true;
    try {
      const formData = new FormData(form);
      await api(`/api/adviser/correction-requests/${form.dataset.reviewRequest}/review`, {
        method: "POST",
        body: JSON.stringify({
          status: button.value,
          reviewer_note: formData.get("reviewer_note"),
        }),
      });
      showToast(button.value === "reviewed" ? "Request marked reviewed" : "Request dismissed");
      await loadAdviserCorrectionRequests();
    } catch (error) {
      showToast(error.message);
    } finally {
      button.disabled = false;
    }
  });
  document.getElementById("refresh-adviser-requests").addEventListener("click", () => {
    loadAdviserCorrectionRequests().catch((error) => showToast(error.message));
  });
  document.getElementById("adviser-request-status").addEventListener("change", () => {
    loadAdviserCorrectionRequests().catch((error) => showToast(error.message));
  });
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
  const presentCount = data.students.filter((student) => student.attendance_status === "present").length;
  const absentCount = data.students.filter((student) => student.attendance_status === "absent").length;
  const recordedCount = presentCount + absentCount;
  const canModifyAttendance = !data.session ||
    !["upcoming", "finalized"].includes(getScheduleState(data.session));
  document.getElementById("attendance-count").textContent =
    `${recordedCount}/${data.students.length} recorded · ${presentCount} present · ${absentCount} absent · ${data.students.length - recordedCount} unmarked`;
  document.getElementById("attendance-list").innerHTML = data.students.length
    ? data.students.map((student) => `
        <article class="item">
          <h3>${escapeHtml(student.full_name)} ${student.attendance_status ? `<span class="pill ${escapeHtml(student.attendance_status)}">${escapeHtml(student.attendance_status)}</span>` : ""}</h3>
          <p class="meta">${escapeHtml(student.student_id)} · ${escapeHtml(student.course || "No course")}${student.check_in_at ? ` · In ${escapeHtml(student.check_in_at)}` : ""}${student.check_out_at ? ` · Out ${escapeHtml(student.check_out_at)}` : ""}</p>
          <div class="actions">
            <button class="small" data-mark="${student.id}" data-event="${eventId}" data-session="${currentAttendanceSessionId || ""}" data-status="present" ${canModifyAttendance ? "" : "disabled"}>Present</button>
            <button class="small danger" data-mark="${student.id}" data-event="${eventId}" data-session="${currentAttendanceSessionId || ""}" data-status="absent" ${canModifyAttendance ? "" : "disabled"}>Absent / sanction</button>
          </div>
        </article>
      `).join("")
    : "<p class='lede'>There are no students in the roster yet. Import a student list from the Students tab to start taking attendance.</p>";
}

function hasValidAttendanceWindow(form) {
  const startsAt = form.elements.namedItem("attendance_starts_at")?.value;
  const cutoffAt = form.elements.namedItem("attendance_cutoff_at")?.value;
  return Boolean(startsAt && cutoffAt && new Date(cutoffAt) > new Date(startsAt));
}

document.getElementById("event-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const status = document.getElementById("event-form-status");
  if (!hasValidAttendanceWindow(form)) {
    status.className = "banner error";
    status.textContent = "The attendance cutoff must be after the opening time.";
    return;
  }
  submitButton.disabled = true;
  submitButton.textContent = "Saving…";
  status.className = "banner hidden";
  try {
    const savedEvent = await api("/api/events", {
      method: "POST",
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    form.reset();
    status.className = "banner success";
    status.textContent = `“${savedEvent.title}” was saved successfully.`;
    try {
      await Promise.all([loadEvents(), loadStats()]);
    } catch (refreshError) {
      status.textContent = `“${savedEvent.title}” was saved, but the list could not refresh: ${refreshError.message}`;
    }
  } catch (error) {
    status.className = "banner error";
    status.textContent = `Event was not saved: ${error.message}`;
  } finally {
    submitButton.disabled = false;
    submitButton.textContent = "Save event";
  }
});

const sessionForm = document.getElementById("session-form");
sessionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentSessionEventId) return;
  if (!hasValidAttendanceWindow(sessionForm)) {
    showToast("The attendance cutoff must be after the opening time.");
    return;
  }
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
  const isAccountAction = Boolean(
    target.dataset.accountSave ||
    target.dataset.accountActivation ||
    target.dataset.accountDelete
  );
  const isBusyAction = isAccountAction || Boolean(
    target.dataset.assignEvent || target.dataset.delEvent || target.dataset.finalize
  );
  if (isBusyAction) target.disabled = true;
  try {
    if (target.dataset.rosterPage) {
      currentRosterPage = Number(target.dataset.rosterPage);
      await loadStudents(document.getElementById("roster-event-select").value, currentRosterPage);
      return;
    }
    if (target.dataset.delStudent) {
      const studentName = target.getAttribute("aria-label")?.replace(/^Remove\s+/, "") || "this student";
      if (!window.confirm(`Remove ${studentName}? This may also remove their attendance and sanction history.`)) return;
      await api("/api/students/" + target.dataset.delStudent, { method: "DELETE" });
      showToast("Student removed");
      await refresh();
    }
    if (target.dataset.delEvent) {
      const eventTitle = target.closest(".item")?.querySelector("h3")?.textContent || "this event";
      if (!window.confirm(`Delete ${eventTitle}? Its sessions, attendance, and sanctions will also be deleted. This cannot be undone.`)) return;
      await api("/api/events/" + target.dataset.delEvent, { method: "DELETE" });
      showToast("Event deleted");
      document.getElementById("attendance-box").classList.add("hidden");
      await refresh();
    }
    if (target.dataset.assignEvent) {
      const eventId = target.dataset.assignEvent;
      const officerId = document.querySelector(`[data-event-officer="${eventId}"]`).value;
      await api(`/api/events/${eventId}/assignment`, {
        method: "POST",
        body: JSON.stringify({ officer_id: officerId || null }),
      });
      showToast("Event assignment updated");
      await loadEvents();
    }
    if (target.dataset.openEvent) {
      await openAttendance(target.dataset.openEvent, target.dataset.session || null);
    }
    if (target.dataset.addSession) {
      currentSessionEventId = target.dataset.addSession;
      document.getElementById("session-form-box").classList.remove("hidden");
      document.getElementById("session-form-box").scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (target.dataset.studentInfoQr !== undefined) {
      const qrPanel = ensureStudentInfoQrPanel();
      document.getElementById("student-info-qr-image").src =
        `/officer/student-information-qr.svg?v=${Date.now()}`;
      qrPanel.classList.remove("hidden");
      qrPanel.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    if (target.id === "close-student-info-qr") {
      document.getElementById("student-info-qr-panel").classList.add("hidden");
      document.getElementById("student-info-qr-image").removeAttribute("src");
    }
    if (target.id === "print-student-info-qr") {
      document.body.classList.add("qr-printing");
      window.print();
    }
    if (target.dataset.finalize) {
      const eventId = target.dataset.finalize;
      const sessionId = target.dataset.session;
      const sessionName = target.closest(".session-item")?.querySelector("strong")?.textContent || "this session";
      if (!window.confirm(`Finalize ${sessionName}? Every unmarked student will be marked absent and the configured sanctions will be applied. This cannot be undone.`)) return;
      const result = await api(`/api/events/${eventId}/sessions/${sessionId}/finalize`, { method: "POST" });
      showToast(`Session finalized; ${result.newly_absent} students marked absent`);
      await refresh();
    }
    if (target.dataset.accountSave) {
      const row = target.closest("[data-account-row]");
      const currentRole = row.querySelector("[data-account-role]").dataset.originalRole;
      const newRole = row.querySelector("[data-account-role]").value;
      if (currentRole === "officer" && newRole !== "officer" &&
          !window.confirm("Changing this Officer's role will unassign their events and make them shared with other Officers. Continue?")) return;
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
      const row = target.closest("[data-account-row]");
      const currentRole = row.querySelector("[data-account-role]").dataset.originalRole;
      if (currentRole === "officer" && target.dataset.active === "false" &&
          !window.confirm("Deactivating this Officer will unassign their events and make them shared with other Officers. Continue?")) return;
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
  } finally {
    if (isBusyAction && target.isConnected) target.disabled = false;
  }
});

window.addEventListener("afterprint", () => {
  document.body.classList.remove("qr-printing");
});

async function refresh() {
  await Promise.all([loadOfficers(), loadStats(), loadEvents(), loadSanctions(), loadWeather()]);
  await loadStudents();
}

refresh();
