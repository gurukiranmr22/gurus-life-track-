const repeat = document.querySelector('select[name="kind"]');
const preview = document.getElementById("schedule-preview");

if (repeat && preview) {
  const date = repeat.form.elements.namedItem("starts");
  const time = repeat.form.elements.namedItem("at");
  const weekday = new Intl.DateTimeFormat("en-GB", {
    weekday: "long",
    timeZone: "UTC"
  });

  function updateSchedule() {
    if (!date.value || !time.value) {
      preview.textContent = "Choose a start date and time to preview your schedule.";
      return;
    }

    const day = repeat.value === "weekly"
      ? weekday.format(date.valueAsDate)
      : "day";
    preview.textContent = `Repeats every ${day} at ${time.value} (UK time).`;
  }

  repeat.form.addEventListener("input", updateSchedule);
  updateSchedule();
}

document.addEventListener("submit", (event) => {
  const message = event.target.dataset.confirm;
  if (message && !window.confirm(message)) {
    event.preventDefault();
  }
});