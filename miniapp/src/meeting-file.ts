import { dayChoices } from "./schedule";
import type { Meeting } from "./api";

function timestamp(value: Date) {
  return value.toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
}

function escapeText(value: string) {
  return value.replace(/([\\;,])/g, "\\$1").replace(/\r\n?|\n/g, "\\n");
}

// RFC 5545 counts bytes, including the space starting a continuation line.
function fold(line: string) {
  const encoder = new TextEncoder();
  let length = 0;
  let result = "";
  for (const char of line) {
    const bytes = encoder.encode(char).length;
    if (length + bytes > 75) {
      result += "\r\n ";
      length = 1;
    }
    length += bytes;
    result += char;
  }
  return result;
}

export function meetingFile(event: Pick<Meeting, "id" | "start" | "end" | "place">, title: string) {
  return [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Envoy//Meetings//RU", "BEGIN:VEVENT",
    "UID:" + escapeText(event.id) + "@envoy", "DTSTAMP:" + timestamp(new Date()),
    "DTSTART:" + timestamp(new Date(event.start)),
    ...(event.end ? ["DTEND:" + timestamp(new Date(event.end))] : []),
    "SUMMARY:" + escapeText(title),
    ...(event.place ? ["LOCATION:" + escapeText(event.place)] : []),
    "END:VEVENT", "END:VCALENDAR", "",
  ].map(fold).join("\r\n");
}

export function downloadMeeting(event: Meeting, title: string, zone: string) {
  const file = new Blob([meetingFile(event, title)], { type: "text/calendar;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = "envoy-" + dayChoices(zone, new Date(event.start))[0] + ".ics";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}
