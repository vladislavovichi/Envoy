export type AgendaMeeting = {
  title?: string | null
  place?: string | null
  username?: string | null
  first_name?: string | null
}

function tokenize(value: string | null | undefined): string[] {
  return (
    (value ?? '')
      .normalize('NFKC')
      .toLowerCase()
      .replace(/ё/g, 'е')
      .match(/[\p{L}\p{N}][\p{L}\p{M}\p{N}]*/gu) ?? []
  )
}

export function filterAgenda<T extends AgendaMeeting>(
  meetings: readonly T[],
  query: string,
): T[] {
  const queryTokens = tokenize(query)
  if (queryTokens.length === 0) return [...meetings]

  return meetings.filter(({ title, place, username, first_name }) => {
    const words = [title, place, username, first_name].flatMap(tokenize)
    return queryTokens.every(token =>
      words.some(word => word.includes(token)),
    )
  })
}
