import { describe, expect, it } from 'vitest'
import { filterAgenda, type AgendaMeeting } from '../src/filter-agenda'

const meetings = [
  {
    id: 1,
    title: 'Планёрка',
    place: 'Северный зал',
    username: '@team_lead',
    first_name: 'Алёна',
  },
  { id: 2, title: 'Обзор', place: null, username: 'team_ops' },
  { id: 3, title: null, first_name: null },
] satisfies (AgendaMeeting & { id: number })[]

describe('filterAgenda', () => {
  it('matches partial tokens across all four fields in any order', () => {
    expect(filterAgenda(meetings, 'алена @TEAM_LEAD север планер')).toEqual([
      meetings[0],
    ])
  })

  it('requires every token to match the same meeting', () => {
    expect(filterAgenda(meetings, 'планер обзор')).toEqual([])
  })

  it('does not join words across punctuation', () => {
    expect(filterAgenda(meetings, 'teamlead')).toEqual([])
  })

  it('handles null and omitted fields and preserves order', () => {
    expect(filterAgenda(meetings, '@team')).toEqual(meetings.slice(0, 2))
    expect(filterAgenda(meetings, 'missing')).toEqual([])
  })

  it.each(['', '  ', '@_-'])('shows the full agenda for %j', query => {
    expect(filterAgenda(meetings, query)).toEqual(meetings)
  })
})

it("exports UTC times and folds escaped calendar text without splitting Cyrillic", async () => {
  const { meetingFile } = await import("../src/meeting-file");
  const file = meetingFile({ id: "a", start: "2026-12-22T10:00:00+03:00",
    end: null, place: "Кафе, зал 1" }, "Я".repeat(90) + "\nATTENDEE:test");
  expect(file).toContain("DTSTART:20261222T070000Z");
  expect(file).not.toContain("DTEND");
  expect(file).toContain("LOCATION:Кафе\\, зал 1");
  expect(file.replaceAll("\r\n ", "")).toContain("Я".repeat(90) + "\\nATTENDEE:test");
  for (const line of file.split("\r\n")) expect(new TextEncoder().encode(line).length).toBeLessThanOrEqual(75);
});
