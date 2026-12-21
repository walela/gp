import { GP_DATA_CACHE } from '@/lib/data-cache'

const API_BASE = process.env.NEXT_PUBLIC_API_URL || 'https://gp-tracker-hidden-rain-8594.fly.dev/api'

// Public GP data changes only when tournament results or metadata are updated.
// Cache each API URL in Next's Data Cache, then invalidate the shared tag after
// a results deployment or admin edit. The one-day TTL is a safety net in case
// an invalidation webhook is ever missed.
export interface Tournament {
  is_junior?: boolean
  id: string
  name: string
  short_name?: string
  results: number
  status: 'Completed' | 'Upcoming'
  start_date?: string
  end_date?: string
  rounds?: number
  location?: string
  section?: 'open' | 'ladies'
  avgTop10TPR?: number
  avgTop24Rating?: number
}

export interface TournamentPlayer {
  name: string
  fide_id: string | null
  rating: number | null
  federation: string
}

export interface TournamentResult {
  player: TournamentPlayer
  points: number
  tpr: number | null
  has_walkover: boolean
  rating: number | null
  start_rank: number | null
  result_status?: 'valid' | 'walkover' | 'incomplete' | 'withdrawn' | 'unknown' | string
}

interface TournamentInfo {
  name: string
  short_name?: string
  id: string
  source_id?: string | null
  total: number
  page: number
  total_pages: number
  start_date?: string
  end_date?: string
  rounds?: number
  location?: string
  section?: 'open' | 'ladies'
  sibling_id?: string | null
  avgTop10TPR?: number
  avgTop24Rating?: number
}

export interface JuniorStandingsDetails extends TournamentInfo {
  is_junior: true
  start_date: string
  section: 'open' | 'ladies'
  rounds: number
  results: (Pick<JuniorResult, 'rank' | 'start_rank' | 'points' | 'tpr'> & {
    player: TournamentPlayer & { profile_id: string }
  })[]
}

export type TournamentDetails = JuniorStandingsDetails | (TournamentInfo & {
  is_junior?: false
  results: TournamentResult[]
})

export interface PlayerResult {
  tournament_id: string
  tournament_name: string
  start_date?: string
  end_date?: string
  points: number
  tpr: number | null
  rating_in_tournament: number | null
  start_rank: number | null
  chess_results_url: string
  player_card_url: string
  rounds: number
  location?: string
  result_status?: 'valid' | 'walkover' | 'incomplete' | 'withdrawn' | string
  section?: 'open' | 'ladies'
  has_ladies_section?: boolean
}

export interface JuniorResult {
  tournament_id: string
  section: 'open' | 'ladies'
  start_rank: number
  rank: number
  points: number
  rounds: number
  tpr: number | null
  player_card_url: string
}

export interface PlayerDetails {
  junior_results?: JuniorResult[]
  name: string
  fide_id: string | null
  federation: string
  gender: string | null
  current_fide_rating: number | null
  latest_tournament_rating: number | null
  ranking: (PlayerRanking & { current_rank?: number }) | null
  results: PlayerResult[]
}

export interface PlayerRanking {
  name: string
  fide_id: string | null
  rating: number | null
  tournaments_played: number
  best_1: number
  tournament_1: string | null
  best_2: number
  best_3: number
  best_4: number
  // Average columns given to one decimal because they tie with another player's on whole points.
  tied?: string[]
  player_id?: number
  rank_change?: number | null
  previous_rank?: number | null
  is_new?: boolean
  current_rank?: number
}

export interface RankingsResponse {
  rankings: PlayerRanking[]
  top_rankings?: PlayerRanking[]
  total: number
  page: number
  total_pages: number
}

export async function getTournaments(
  params: {
    sort?: string
    dir?: 'asc' | 'desc'
    page?: number
    season?: number
    includeJuniors?: boolean
  } = {}
): Promise<Tournament[]> {
  const searchParams = new URLSearchParams()
  if (params.sort) searchParams.set('sort', params.sort)
  if (params.dir) searchParams.set('dir', params.dir)
  if (params.page) searchParams.set('page', params.page.toString())
  if (params.season) searchParams.set('season', params.season.toString())

  if (params.includeJuniors) searchParams.set('include_juniors', 'true')
  const response = await fetch(`${API_BASE}/tournaments?${searchParams}`, GP_DATA_CACHE)
  if (!response.ok) throw new Error('Failed to fetch tournaments')
  return response.json()
}

export interface SeasonsResponse {
  seasons: number[]
}

export async function getSeasons(): Promise<SeasonsResponse> {
  const response = await fetch(`${API_BASE}/seasons`, GP_DATA_CACHE)
  if (!response.ok) throw new Error('Failed to fetch seasons')
  return response.json()
}

export async function getTournamentDetails(
  id: string,
  params: {
    sort?: string
    dir?: 'asc' | 'desc'
    page?: number
  } = {}
): Promise<TournamentDetails> {
  const searchParams = new URLSearchParams()
  if (params.sort) searchParams.set('sort', params.sort)
  if (params.dir) searchParams.set('dir', params.dir)
  if (params.page) searchParams.set('page', params.page.toString())

  const response = await fetch(`${API_BASE}/tournament/${id}?${searchParams}`, GP_DATA_CACHE)
  if (!response.ok) throw new Error('Failed to fetch tournament details')
  return response.json()
}

export async function getRankings({
  sort = 'best_4',
  dir = 'desc',
  page = 1,
  q,
  season,
  gender,
  includeTop = false,
  all = false
}: {
  sort?: string
  dir?: 'asc' | 'desc'
  page?: number
  q?: string
  season?: number
  gender?: 'f' | 'm'
  includeTop?: boolean
  all?: boolean
} = {}) {
  let url = `${API_BASE}/rankings?sort=${sort}&dir=${dir}&page=${page}`
  if (q) {
    url += `&q=${encodeURIComponent(q)}`
  }
  if (season) {
    url += `&season=${season}`
  }
  if (gender) {
    url += `&gender=${gender}`
  }
  if (includeTop) {
    url += '&include_top=true'
  }
  if (all) {
    url += '&all=true'
  }
  const res = await fetch(url, GP_DATA_CACHE)
  const data = await res.json()
  return data as RankingsResponse
}

export async function getPlayer(id: string, params: { season?: number; gender?: string } = {}): Promise<PlayerDetails> {
  const searchParams = new URLSearchParams()
  if (params.season) searchParams.set('season', params.season.toString())
  if (params.gender) searchParams.set('gender', params.gender)
  const queryString = searchParams.toString()
  const url = queryString ? `${API_BASE}/player/${id}?${queryString}` : `${API_BASE}/player/${id}`
  const res = await fetch(url, GP_DATA_CACHE)
  if (!res.ok) throw new Error(res.status === 404 ? 'Player not found' : 'Failed to fetch player')
  return res.json()
}

export async function getTournament(
  id: string,
  params: {
    sort?: string
    dir?: 'asc' | 'desc'
    page?: number
  } = {}
): Promise<TournamentDetails> {
  const searchParams = new URLSearchParams()
  if (params.sort) searchParams.set('sort', params.sort)
  if (params.dir) searchParams.set('dir', params.dir)
  if (params.page) searchParams.set('page', params.page.toString())

  const res = await fetch(`${API_BASE}/tournament/${id}?${searchParams}`, GP_DATA_CACHE)
  const data = await res.json()
  return data as TournamentDetails
}

export async function refreshTournament(id: string): Promise<{ status: string }> {
  const response = await fetch(`${API_BASE}/refresh/${id}`, { cache: 'no-store' })
  if (!response.ok) throw new Error('Failed to refresh tournament')
  return response.json()
}

export type LiveCategory = 'open' | 'ladies'

export interface LiveSnapshot {
  points: number
  games: number
  tpr: number | null
  status: 'valid' | 'walkover' | 'incomplete'
}

export interface LiveGame {
  kind: 'game' | 'forfeit' | 'bye' | 'unpaired'
  score: number
  color: 'w' | 'b' | null
  opponent: string | null
  opponent_rating: number | null
}

export interface LiveRound extends LiveSnapshot {
  // Null when the player wasn't paired in the round.
  game: LiveGame | null
}

export interface LiveNextGame {
  round: number
  color: 'w' | 'b'
  opponent: string | null
  opponent_rating: number | null
  // Performance after a win, draw or loss in this game.
  tpr: { win: number; draw: number; loss: number }
}

export interface LiveResult extends LiveSnapshot {
  section: LiveCategory
  // The result after each completed round, starting with round 1.
  rounds: LiveRound[]
  // The player's game in the next round while it's being played.
  next?: LiveNextGame | null
}

export interface LivePlayer {
  fide_id: string | null
  name: string
  rank: number
  rank_before: number | null
  tournaments_played: number
  best_1: number
  best_2: number
  best_3: number
  best_4: number
  live: LiveResult | null
}

export interface LiveFieldResult {
  round: number
  kind: LiveGame['kind']
  // Null while the game is being played.
  score: number | null
  // Start number; null for byes.
  opponent: number | null
}

// A player in a section, Kenyan or not, by start number.
export interface LiveFieldPlayer {
  snr: number
  fide_id: string | null
  rating: number | null
  results: LiveFieldResult[]
}

export interface LiveSection {
  id: string
  completed_round: number
  paired_round: number
  field?: LiveFieldPlayer[]
}

export interface LiveStandings {
  live: true
  event: string
  rounds: number
  updated_at: string
  sections: Partial<Record<LiveCategory, LiveSection>>
  categories: Record<LiveCategory, LivePlayer[]>
}

// Live standings change every round, so they skip the tagged Data Cache.
export async function getLiveStandings(): Promise<LiveStandings | null> {
  try {
    const res = await fetch(`${API_BASE}/live`, { next: { revalidate: 60 } })
    if (!res.ok) return null
    const data = await res.json()
    return data.live ? (data as LiveStandings) : null
  } catch {
    return null
  }
}

export interface TopPlayersResponse {
  topPlayers: PlayerRanking[]
}

export async function getTopPlayers({
  count = 9,
  sortBy = 'best_4',
  dir = 'desc',
  q = '',
  season,
  gender
}: {
  count?: number
  sortBy?: string
  dir?: 'asc' | 'desc'
  q?: string
  season?: number
  gender?: 'f' | 'm'
} = {}): Promise<TopPlayersResponse> {
  const data = await getRankings({ sort: sortBy, dir, page: 1, q, season, gender })

  return {
    topPlayers: data.rankings.slice(0, count)
  }
}

export interface Insight {
  category: string
  title: string
  detail: string
  data: unknown
}

export interface InsightsResponse {
  season: number
  total_players: number
  total_tournaments: number
  insights: Insight[]
}

export async function getInsights(season: number): Promise<InsightsResponse> {
  const res = await fetch(`${API_BASE}/${season}/insights`, GP_DATA_CACHE)
  if (!res.ok) throw new Error('Failed to fetch insights')
  return res.json()
}

export async function getTournamentAllResults(id: string): Promise<TournamentDetails['results']> {
  const res = await fetch(`${API_BASE}/tournament/${id}?all_results=true`, GP_DATA_CACHE)
  const data = await res.json()
  return data.results
}
