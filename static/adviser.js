const toast = document.getElementById("toast");
const eventList = document.getElementById("adviser-event-list");
const attendancePanel = document.getElementById("adviser-attendance");
const historyPanel = document.getElementById("adviser-history");
const program = document.body.dataset.program || "";
let adviserEvents = [];
let currentEventId = null;
let currentSessionId = null;
let toastTimeout = null;

function showToast(message) {
  toast.textContent = message;
  toast.classList.remove("hidden");
  window.clearTimeout(toastTimeout);
  toastTimeout = window.setTimeout(() => toast.classList.add("hidden"), 6000);
}

function escapeHtml(value) {
  const element = document.createElement("span");
  element.textContent = value == null ? "" : String(value);
  return element.innerHTML;
}

async function api(url, options = {}) {
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
  const headers = {
    ...(options.body ? { "Content-Type": "application/json" } : {}),
    ...(csrfToken && options.method && options.method !== "GET" ? { "X-CSRF-Token": csrfToken } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(url, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

function getScheduleState(schedule) {
  if (schedule.finalized_at) return "finalized";
  if (!schedule.attendance_starts_at || !schedule.attendance_cutoff_at) return "unscheduled";
  const start = new Date(schedule.attendance_starts_at.replace(" ", "T"));
  const cutoff = new Date(schedule.attendance_cutoff_at.replace(" ", "T"));
  const now = new Date();
  if (Number.isNaN(start.getTime()) || Number.isNaN(cutoff.getTime())) return "unscheduled";
  if (now < start) return "upcoming";
  if (now < cutoff) return "open";
  return "needs-finalization";
}

function getEventState(event) {
  const schedules = event.sessions?.length ? event.sessions : [event];
  const states = schedules.map(getScheduleState);
  if (states.every((state) => state === "finalized")) return "finalized";
  if (states.includes("needs-finalization")) return "needs-finalization";
  if (states.includes("open")) return "open";
  if (states.every((state) => state === "upcoming")) return "upcoming";
  return "unscheduled";
}

function renderEvents() {
  const query = document.getElementById("adviser-event-search").value.trim().toLowerCase();
  const date = document.getElementById("adviser-event-date").value;
  const status = document.getElementById("adviser-event-status").value;
  const events = adviserEvents.filter((event) => {
    const matchesText = !query ||
      `${event.title} ${event.location || ""}`.toLowerCase().includes(query);
    const matchesDate = !date || event.event_date === date;
    const matchesStatus = !status || getEventState(event) === status;
    return matchesText && matchesDate && matchesStatus;
  });
  eventList.innerHTML = events.length
    ? events.map((event) => {
        const state = getEventState(event);
        const sessions = (event.sessions || []).map((item) => `
          <p class="meta">${escapeHtml(item.session_name)} · ${escapeHtml(item.attendance_starts_at || "Not scheduled")} · ${escapeHtml(item.recorded_count || 0)}/${escapeHtml(item.roster_count || 0)} recorded</p>
        `).join("");
        return `
          <article class="item">
            <div class="row-between">
              <h3>${escapeHtml(event.title)}</h3>
              <span class="pill event-status ${state}">${escapeHtml(state.replaceAll("-", " "))}</span>
            </div>
            <p class="meta">${escapeHtml(event.event_date)} · ${escapeHtml(event.location || "No location")} · Present ${Number(event.present_count) || 0} · Absent ${Number(event.absent_count) || 0}</p>
            ${sessions}
            <div class="actions">
              <button type="button" class="small" data-view-event="${Number(event.id)}">View attendance</button>
              ${(Number(event.present_count) || 0) + (Number(event.absent_count) || 0) > 0
                ? `<a class="ghost small" href="/reports/events/${Number(event.id)}" target="_blank" rel="noopener">Print report</a>`
                : `<span class="meta">Report available after attendance is recorded.</span>`}
            </div>
          </article>
        `;
      }).join("")
    : !program
      ? "<p class='lede'>An Admin must assign a program to your account before event data is available.</p>"
      : adviserEvents.length
        ? "<p class='lede'>No events match these filters.</p>"
        : "<p class='lede'>No events are available yet.</p>";
}

async function loadOverview() {
  const params = new URLSearchParams();
  const startDate = document.getElementById("adviser-start-date").value;
  const endDate = document.getElementById("adviser-end-date").value;
  if (startDate) params.set("start_date", startDate);
  if (endDate) params.set("end_date", endDate);
  const suffix = params.toString() ? `?${params}` : "";
  const overview = await api(`/api/adviser/overview${suffix}`);
  document.getElementById("adviser-stats").innerHTML = `
    <div class="stat"><span>Students</span><strong>${overview.students}</strong></div>
    <div class="stat"><span>Events with attendance</span><strong>${overview.events}</strong></div>
    <div class="stat"><span>Present records</span><strong>${overview.present}</strong></div>
    <div class="stat"><span>Absent records</span><strong>${overview.absent}</strong></div>
    <div class="stat"><span>Attendance rate</span><strong>${Number(overview.attendance_rate).toFixed(1)}%</strong></div>
  `;
}

async function loadEvents() {
  adviserEvents = await api("/api/events");
  renderEvents();
}

async function loadAnnouncements() {
  const items = await api("/api/announcements");
  document.getElementById("adviser-announcements").innerHTML = items.length
    ? items.map((item) => `
        <article class="item">
          <h3>${escapeHtml(item.title)}</h3>
          <p>${escapeHtml(item.body).replace(/\n/g, "<br>")}</p>
          <p class="meta">Posted by ${escapeHtml(item.author)} · ${escapeHtml(item.created_at)}</p>
        </article>
      `).join("")
    : "<p class='lede'>No announcements have been published.</p>";
}

async function loadMyCorrectionRequests() {
  const requests = await api("/api/adviser/correction-requests/mine");
  const container = document.getElementById("adviser-correction-requests");
  container.innerHTML = requests.length
    ? requests.map((item) => `
        <article class="item">
          <div class="row-between">
            <h3>${escapeHtml(item.student_name)} · ${escapeHtml(item.event_title)}</h3>
            <span class="pill ${escapeHtml(item.status)}">${escapeHtml(item.status)}</span>
          </div>
          <p class="meta">${escapeHtml(item.event_date)}${item.session_name ? ` · ${escapeHtml(item.session_name)}` : ""} · Requested ${escapeHtml(item.requested_status)}${item.current_status ? ` (recorded ${escapeHtml(item.current_status)})` : " (not recorded)"}</p>
          <p>${escapeHtml(item.reason)}</p>
          ${item.reviewer_note ? `<p class="meta">Review note: ${escapeHtml(item.reviewer_note)}</p>` : ""}
        </article>
      `).join("")
    : "<p class='lede'>You have not submitted any attendance review requests.</p>";
}

async function showAttendance(eventId, sessionId = null) {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const data = await api(`/api/events/${eventId}/attendance${query}`);
  currentEventId = Number(eventId);
  currentSessionId = data.session?.id ?? null;
  document.getElementById("adviser-event-title").textContent = data.event.title;
  const statusCounts = data.students.reduce((counts, student) => {
    if (student.attendance_status === "present") counts.present += 1;
    if (student.attendance_status === "absent") counts.absent += 1;
    return counts;
  }, { present: 0, absent: 0 });
  document.getElementById("adviser-event-meta").textContent =
    `${data.event.event_date} · ${data.students.length} students · ${statusCounts.present} present · ${statusCounts.absent} absent`;

  const event = adviserEvents.find((item) => Number(item.id) === Number(eventId));
  const sessions = event?.sessions || [];
  const sessionSelect = document.getElementById("adviser-session-select");
  sessionSelect.innerHTML = sessions.length
    ? sessions.map((item) => `<option value="${Number(item.id)}">${escapeHtml(item.session_name)}</option>`).join("")
    : "<option value=''>Event attendance</option>";
  sessionSelect.value = data.session?.id == null ? "" : String(data.session.id);
  sessionSelect.disabled = sessions.length < 2;

  const list = document.getElementById("adviser-attendance-list");
  list.innerHTML = data.students.length
    ? data.students.map((student) => {
        const status = student.attendance_status || "not recorded";
        const desiredStatus = student.attendance_status === "present" ? "absent" : "present";
        return `
          <article class="item">
            <h3>${escapeHtml(student.full_name)} <span class="pill ${escapeHtml(student.attendance_status || "pending")}">${escapeHtml(status)}</span></h3>
            <p class="meta">${escapeHtml(student.student_id)} · ${escapeHtml(student.course || "No program")}${student.marked_at ? ` · Marked ${escapeHtml(student.marked_at)}` : ""}${student.check_in_at ? ` · Check-in ${escapeHtml(student.check_in_at)}` : ""}${student.check_out_at ? ` · Check-out ${escapeHtml(student.check_out_at)}` : ""}</p>
            <details class="adviser-request-details">
              <summary>Request attendance review</summary>
              <form class="adviser-correction-form" data-event="${Number(eventId)}" data-session="${data.session?.id ?? ""}" data-student="${Number(student.id)}">
                <label>Correct status
                  <select name="requested_status" required>
                    <option value="present" ${desiredStatus === "present" ? "selected" : ""}>Present</option>
                    <option value="absent" ${desiredStatus === "absent" ? "selected" : ""}>Absent</option>
                  </select>
                </label>
                <label>Reason
                  <textarea name="reason" minlength="10" maxlength="2000" rows="2" required placeholder="Explain what should be reviewed"></textarea>
                </label>
                <button type="submit" class="small">Send review request</button>
              </form>
            </details>
          </article>
        `;
      }).join("")
    : "<p class='lede'>No students are in your assigned program.</p>";

  attendancePanel.classList.remove("hidden");
  attendancePanel.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function searchStudents(query) {
  const results = document.getElementById("adviser-student-results");
  results.innerHTML = "<p class='lede'>Searching…</p>";
  const data = await api(`/api/adviser/students?q=${encodeURIComponent(query)}`);
  results.innerHTML = data.students.length
    ? data.students.map((student) => `
        <article class="item row-between">
          <div><h3>${escapeHtml(student.full_name)}</h3><p class="meta">${escapeHtml(student.student_id)} · ${escapeHtml(student.course)}</p></div>
          <button type="button" class="small" data-view-history="${Number(student.id)}">View history</button>
        </article>
      `).join("") + (data.has_more ? "<p class='meta'>More matches exist. Refine the search to narrow the results.</p>" : "")
    : "<p class='lede'>No student in your assigned program matched that search.</p>";
}

async function showStudentHistory(studentId) {
  const data = await api(`/api/adviser/students/${studentId}/attendance`);
  document.getElementById("adviser-history-title").textContent = `${data.student.full_name} · Attendance history`;
  const list = document.getElementById("adviser-history-list");
  list.innerHTML = data.records.length
    ? data.records.map((record) => `
        <article class="item">
          <div class="row-between">
            <h3>${escapeHtml(record.event_title)}</h3>
            <span class="pill ${escapeHtml(record.attendance_status)}">${escapeHtml(record.attendance_status)}</span>
          </div>
          <p class="meta">${escapeHtml(record.event_date)} · ${escapeHtml(record.session_name || "Legacy event attendance")} · Marked ${escapeHtml(record.marked_at || "—")}</p>
          <p class="meta">Check-in ${escapeHtml(record.check_in_at || "—")} · Check-out ${escapeHtml(record.check_out_at || "—")}</p>
        </article>
      `).join("")
    : "<p class='lede'>No attendance history is recorded for this student.</p>";
  historyPanel.classList.remove("hidden");
  historyPanel.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function submitCorrectionRequest(form) {
  const button = form.querySelector("button[type='submit']");
  button.disabled = true;
  try {
    const formData = new FormData(form);
    await api("/api/adviser/correction-requests", {
      method: "POST",
      body: JSON.stringify({
        event_id: Number(form.dataset.event),
        session_id: form.dataset.session ? Number(form.dataset.session) : null,
        student_pk: Number(form.dataset.student),
        requested_status: formData.get("requested_status"),
        reason: formData.get("reason"),
      }),
    });
    form.reset();
    showToast("Attendance review request sent");
    await loadMyCorrectionRequests();
  } finally {
    button.disabled = false;
  }
}

document.getElementById("adviser-event-search").addEventListener("input", renderEvents);
document.getElementById("adviser-event-date").addEventListener("change", renderEvents);
document.getElementById("adviser-event-status").addEventListener("change", renderEvents);
document.getElementById("apply-adviser-dates").addEventListener("click", () => {
  loadOverview().catch((error) => showToast(error.message));
});
document.getElementById("clear-adviser-dates").addEventListener("click", () => {
  document.getElementById("adviser-start-date").value = "";
  document.getElementById("adviser-end-date").value = "";
  loadOverview().catch((error) => showToast(error.message));
});

eventList.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-view-event]") : null;
  if (button) showAttendance(button.dataset.viewEvent).catch((error) => showToast(error.message));
});

document.getElementById("adviser-session-select").addEventListener("change", (event) => {
  if (currentEventId) {
    showAttendance(currentEventId, event.target.value || null).catch((error) => showToast(error.message));
  }
});

document.getElementById("adviser-attendance-list").addEventListener("submit", (event) => {
  if (event.target instanceof HTMLFormElement && event.target.matches(".adviser-correction-form")) {
    event.preventDefault();
    submitCorrectionRequest(event.target).catch((error) => showToast(error.message));
  }
});

document.getElementById("adviser-student-search").addEventListener("submit", (event) => {
  event.preventDefault();
  const query = new FormData(event.currentTarget).get("q").trim();
  searchStudents(query).catch((error) => showToast(error.message));
});

document.getElementById("adviser-student-results").addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-view-history]") : null;
  if (button) showStudentHistory(button.dataset.viewHistory).catch((error) => showToast(error.message));
});

document.getElementById("close-adviser-attendance").addEventListener("click", () => {
  attendancePanel.classList.add("hidden");
});
document.getElementById("close-adviser-history").addEventListener("click", () => {
  historyPanel.classList.add("hidden");
});

api("/api/weather").then((weather) => {
  document.getElementById("adviser-weather").textContent =
    `${weather.location}: ${weather.temperature}°C · humidity ${weather.humidity}%`;
}).catch((error) => {
  document.getElementById("adviser-weather").textContent = error.message;
});

Promise.all([loadAnnouncements(), loadEvents(), loadMyCorrectionRequests()])
  .then(() => loadOverview())
  .catch((error) => showToast(error.message));
