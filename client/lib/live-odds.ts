import forecastJson from './qualification-forecast.json'
import type { ForecastEntry, Kenya1Race } from './qualification-odds'
import { getQualifierConfig } from './qualifiers'
import type { LiveCategory, LiveFieldPlayer, LiveFieldResult, LiveSnapshot, LiveStandings } from '@/services/api'

// Plays out the rest of the event game by game, then applies the same qualification rules as the
// published forecast (qualification_model.py). Games being played and the next round's pairings are
// used as they stand; later rounds are paired by score without rematches. Each game is drawn from the
// two players' strengths, and a contender's TPR is worked out from their games as Chess-Results does.
// Server-only: it imports the full forecast file.
interface ForecastFile {
  season: number
  categories: Record<LiveCategory, { players: Record<string, ForecastEntry>; kenya1?: Kenya1Race }>
}

const forecast = forecastJson as unknown as ForecastFile

const SIMS = 5000
const SPOTS = 9
// A woman who makes both teams takes the Ladies place, so Ladies is settled first.
const CATEGORY_ORDER: LiveCategory[] = ['ladies', 'open']
// Chess-Results rates unrated opponents at 1400 in its performance ratings.
const UNRATED = 1400
// What unrated players actually play at. Against rated players in rounds 1-4 of the 2026 Karen Open
// they played like 1480s in the Open (57 games) and 1300s in the Ladies (30 games).
const UNRATED_STRENGTH: Record<LiveCategory, number> = { open: 1450, ladies: 1300 }
// A favourite's TPR against a mixed field comes out below their playing strength, so players with a
// forecast play 40 above their expected TPR. A full simulated event then lands on the expected TPR in
// the Open and 15 below it in the Ladies.
const STRENGTH_SHIFT = 40
// Draw chance between equal players, shrinking with the gap. Fitted to rounds 1-4 of the 2026 Karen
// Open: 28 draws in 183 Open games, 14 in 81 Ladies games.
const EVEN_DRAW = 0.3
// How far a player's form at this event strays from their expected TPR, on top of the luck of the
// games, so a full event's TPRs spread as widely as the forecast's swing.
const FORM_SD = 60
// FIDE rating difference for a percentage score of 50-100% (Handbook B.02, 8.1.2).
const DP = [
  0, 7, 14, 21, 29, 36, 43, 50, 57, 65, 72, 80, 87, 95, 102, 110, 117, 125, 133, 141,
  149, 158, 166, 175, 184, 193, 202, 211, 220, 230, 240, 251, 262, 273, 284, 296, 309, 322,
  336, 351, 366, 383, 401, 422, 444, 470, 501, 538, 589, 677, 800,
]

// Random draws keyed by what they're for, so each round's odds share the same simulated events.
const GAME = 1
const FORM = 2
const VOID = 3
const KENYA1 = 4
const JUNIOR = 5

export type OddsByCategory = Record<LiveCategory, Record<string, number>>

export interface LiveOdds {
  current: OddsByCategory
  // Odds once round 1 was paired, before any results: everyone playing is known to be there.
  start: OddsByCategory
  // Odds after each completed round, starting with round 1.
  rounds: OddsByCategory[]
}

function mix(hash: number, value: number): number {
  hash = Math.imul(hash ^ value, 0xcc9e2d51)
  hash = (hash << 15) | (hash >>> 17)
  return Math.imul(hash, 0x1b873593)
}

function uniform(sim: number, stream: number, a: number, b: number): number {
  let hash = mix(mix(mix(mix(1700, sim), stream), a), b)
  hash = Math.imul(hash ^ (hash >>> 16), 0x85ebca6b)
  hash = Math.imul(hash ^ (hash >>> 13), 0xc2b2ae35)
  return ((hash ^ (hash >>> 16)) >>> 0) / 4294967296
}

function normal(sim: number, stream: number, a: number): number {
  return Math.sqrt(-2 * Math.log(1 - uniform(sim, stream, a, 0))) * Math.cos(2 * Math.PI * uniform(sim, stream, a, 1))
}

function performance(opponents: number, games: number, points: number): number {
  const percent = Math.floor(points * 100 / games + 0.5)
  const difference = percent >= 50 ? DP[percent - 50] : -DP[50 - percent]
  return Math.floor(opponents / games + difference + 0.5)
}

// Standings order (most events counted, then the best average up to 4, then FIDE ID) packed into one
// number to sort, ending in the player's index.
function standingsKey(count: number, sum: number, index: number, players: number): number {
  const average = count === 0 ? 0 : Math.floor(sum / count + 0.5)
  return ((4 - count) * 4096 + 4095 - average) * players + index
}

function pick(random: number, options: Array<[string, number]>): string | null {
  let total = 0
  for (const [id, p] of options) {
    total += p
    if (random < total) return id
  }
  return null
}

interface Contender {
  id: string
  index: number
  snapshot: (round: number | null) => LiveSnapshot | null
  walkover: number
}

interface Field {
  section: LiveCategory
  tag: number
  completed: number
  players: LiveFieldPlayer[]
  snr: Int32Array
  // Pairing order within a score group; unrated players come last.
  rating: Int32Array
  // Opponent rating as counted in a TPR.
  tprRating: Float64Array
  strength: Float64Array
  // Each player's form in each simulated event, by sim then player.
  form: Float64Array
  contenders: Contender[]
}

function factorsFor(fideId: string | null, section: LiveCategory) {
  if (!fideId) return undefined
  const other: LiveCategory = section === 'open' ? 'ladies' : 'open'
  return (forecast.categories[section].players[fideId] ?? forecast.categories[other].players[fideId])?.factors
}

function fields(data: LiveStandings): Field[] {
  const result: Field[] = []
  CATEGORY_ORDER.forEach((section, tag) => {
    const info = data.sections[section]
    if (!info?.field) return
    const players = info.field
    const n = players.length
    const field: Field = {
      section,
      tag,
      completed: info.completed_round,
      players,
      snr: Int32Array.from(players, player => player.snr),
      rating: Int32Array.from(players, player => player.rating ?? 0),
      tprRating: Float64Array.from(players, player => player.rating || UNRATED),
      strength: Float64Array.from(players, player => {
        const expected = factorsFor(player.fide_id, section)?.expected_tpr
        return expected !== undefined ? expected + STRENGTH_SHIFT : player.rating || UNRATED_STRENGTH[section]
      }),
      form: Float64Array.from({ length: SIMS * n }, (_, k) =>
        FORM_SD * normal(Math.floor(k / n), (FORM << 8) | tag, players[k % n].snr)
      ),
      contenders: [],
    }
    const byFideId = new Map(players.flatMap((player, index) => player.fide_id ? [[player.fide_id, index] as const] : []))
    const seen = new Set<string>()
    for (const category of CATEGORY_ORDER) {
      for (const player of data.categories[category]) {
        const live = player.live
        if (!live || live.section !== section || !player.fide_id || seen.has(player.fide_id)) continue
        const index = byFideId.get(player.fide_id)
        const factors = factorsFor(player.fide_id, section)
        if (index === undefined || !factors) continue
        seen.add(player.fide_id)
        const history = live.rounds ?? []
        field.contenders.push({
          id: player.fide_id,
          index,
          snapshot: round => round === null ? live
            : round === 0 ? { points: 0, games: 0, tpr: null, status: 'valid' }
            : history[Math.min(round, history.length) - 1] ?? null,
          walkover: factors.walkover,
        })
      }
    }
    result.push(field)
  })
  return result
}

// The section as it stood after `cutoff` rounds, plus the results already in from the next round
// when `partial`. Games of the next round that aren't counted are played out first.
interface Start {
  points: Float64Array
  met: Uint8Array
  hadBye: Uint8Array
  opponents: Float64Array
  games: Int32Array
  gamePoints: Float64Array
  boards: number[]
  boardsRound: number
  firstRound: number
  active: number[]
}

function startFrom(field: Field, cutoff: number, partial: boolean): Start {
  const n = field.players.length
  const index = new Map(field.players.map((player, i) => [player.snr, i]))
  const start: Start = {
    points: new Float64Array(n),
    met: new Uint8Array(n * n),
    hadBye: new Uint8Array(n),
    opponents: new Float64Array(n),
    games: new Int32Array(n),
    gamePoints: new Float64Array(n),
    boards: [],
    boardsRound: cutoff + 1,
    firstRound: 1,
    active: [],
  }
  // Byes are known once the round is paired.
  const counted = (result: LiveFieldResult) =>
    result.round <= cutoff || result.opponent === null || (partial && result.score !== null)

  let latest = 0
  field.players.forEach((player, i) => {
    for (const result of player.results) {
      if (result.round > cutoff + 1) continue
      latest = Math.max(latest, result.round)
      const j = result.opponent === null ? undefined : index.get(result.opponent)
      if (!counted(result)) {
        if (j === undefined) continue
        start.met[i * n + j] = 1
        if (i < j) start.boards.push(i, j)
        continue
      }
      const score = result.score ?? 0
      start.points[i] += score
      if (result.kind === 'bye') start.hadBye[i] = 1
      if (j === undefined) continue
      start.met[i * n + j] = 1
      if (result.kind === 'game') {
        start.opponents[i] += field.tprRating[j]
        start.games[i] += 1
        start.gamePoints[i] += score
      }
    }
  })

  start.firstRound = latest + 1
  // Players left out of the latest round, or who lost it by forfeit, have stopped playing.
  field.players.forEach((player, i) => {
    const result = player.results.find(result => result.round === latest)
    const gone = latest > 0 && (
      !result ||
      result.kind === 'unpaired' ||
      (result.kind === 'forfeit' && result.score === 0 && counted(result))
    )
    if (!gone) start.active.push(i)
  })
  return start
}

// Swiss pairing by score group: the top half meets the bottom half in order, avoiding rematches, and
// whoever is left drops to the next group.
function pairGroup(pool: number[], pairs: number[], met: Uint8Array, n: number): number[] {
  const half = pool.length >> 1
  const lower = pool.length - half
  const used = new Uint8Array(pool.length)
  for (let a = 0; a < half; a++) {
    for (let step = 0; step < lower; step++) {
      const b = half + (a + step) % lower
      if (used[b] || met[pool[a] * n + pool[b]]) continue
      used[a] = used[b] = 1
      pairs.push(pool[a], pool[b])
      break
    }
  }
  const left = pool.filter((_, k) => !used[k])
  const carry: number[] = []
  while (left.length > 0) {
    const a = left.shift()!
    const k = left.findIndex(b => !met[a * n + b])
    if (k < 0) carry.push(a)
    else pairs.push(a, left.splice(k, 1)[0])
  }
  return carry
}

function pairRound(order: number[], points: Float64Array, met: Uint8Array, n: number, hadBye: Uint8Array) {
  const pairs: number[] = []
  let carry: number[] = []
  for (let g = 0; g < order.length;) {
    let h = g
    while (h < order.length && points[order[h]] === points[order[g]]) h++
    carry = pairGroup(carry.concat(order.slice(g, h)), pairs, met, n)
    g = h
  }
  let bye: number | null = null
  if (carry.length % 2 === 1) {
    let k = carry.length - 1
    while (k > 0 && hadBye[carry[k]]) k--
    bye = carry.splice(k, 1)[0]
  }
  // Anyone still unpaired takes the next player down, a rematch only if nobody new is left.
  while (carry.length > 0) {
    const a = carry.shift()!
    const k = Math.max(carry.findIndex(b => !met[a * n + b]), 0)
    pairs.push(a, carry.splice(k, 1)[0])
  }
  return { pairs, bye }
}

interface SectionRun {
  field: Field
  start: Start
  // Contenders whose result can still count, with the games they have left.
  playing: Array<{ id: string; index: number; left: number; walkover: number }>
  points: Float64Array
  met: Uint8Array
  hadBye: Uint8Array
  opponents: Float64Array
  games: Int32Array
  gamePoints: Float64Array
  strength: Float64Array
  order: Int32Array
}

function playOut(run: SectionRun, sim: number, total: number) {
  const { field, start, points, met, hadBye, opponents, games, gamePoints, strength, order } = run
  const n = field.players.length
  points.set(start.points)
  met.set(start.met)
  hadBye.set(start.hadBye)
  opponents.set(start.opponents)
  games.set(start.games)
  gamePoints.set(start.gamePoints)
  for (let i = 0; i < n; i++) strength[i] = field.strength[i] + field.form[sim * n + i]

  const record = (i: number, j: number, score: number) => {
    points[i] += score
    met[i * n + j] = 1
    opponents[i] += field.tprRating[j]
    games[i] += 1
    gamePoints[i] += score
  }
  const play = (i: number, j: number, round: number) => {
    // The lower start number is drawn for, so a game comes out the same whichever way round it's passed.
    const a = field.snr[i] < field.snr[j] ? i : j
    const b = a === i ? j : i
    const expected = 1 / (1 + 10 ** ((strength[b] - strength[a]) / 400))
    const draw = EVEN_DRAW * (1 - Math.abs(2 * expected - 1))
    const u = uniform(sim, (GAME << 8) | (round << 1) | field.tag, field.snr[a], field.snr[b])
    const score = u < expected - draw / 2 ? 1 : u < expected + draw / 2 ? 0.5 : 0
    record(a, b, score)
    record(b, a, 1 - score)
  }

  for (let k = 0; k < start.boards.length; k += 2) play(start.boards[k], start.boards[k + 1], start.boardsRound)
  for (let round = start.firstRound; round <= total; round++) {
    // By score, then rating (unrated last), then start number, packed into one number to sort.
    start.active.forEach((i, k) => {
      order[k] = ((64 - 2 * points[i]) * 4096 + 4095 - field.rating[i]) * n + i
    })
    order.sort()
    const { pairs, bye } = pairRound(Array.from(order, key => key % n), points, met, n, hadBye)
    if (bye !== null) {
      points[bye] += 1
      hadBye[bye] = 1
    }
    for (let k = 0; k < pairs.length; k += 2) play(pairs[k], pairs[k + 1], round)
  }
}

// round null uses every game played so far, including the round in progress.
function simulate(data: LiveStandings, sections: Field[], round: number | null): OddsByCategory {
  const total = data.rounds
  const runs: SectionRun[] = sections.map(field => {
    const n = field.players.length
    const cutoff = round === null ? field.completed : Math.min(round, field.completed)
    const start = startFrom(field, cutoff, round === null || round > field.completed)
    const pending = new Set(start.boards)
    const active = new Set(start.active)
    const playing = field.contenders
      .filter(contender => contender.snapshot(round)?.status === 'valid')
      .map(({ id, index, walkover }) => ({
        id,
        index,
        walkover,
        left: (pending.has(index) ? 1 : 0) + (active.has(index) ? Math.max(total - start.firstRound + 1, 0) : 0),
      }))
    return {
      field,
      start,
      playing,
      points: new Float64Array(n),
      met: new Uint8Array(n * n),
      hadBye: new Uint8Array(n),
      opponents: new Float64Array(n),
      games: new Int32Array(n),
      gamePoints: new Float64Array(n),
      strength: new Float64Array(n),
      order: new Int32Array(start.active.length),
    }
  })

  const categories = CATEGORY_ORDER.map((category, categoryTag) => {
    const { players: entries, kenya1 } = forecast.categories[category]
    const config = getQualifierConfig(forecast.season, category)
    const contenders = Object.entries(entries)
      .filter(([, entry]) => entry.status === 'forecast' && entry.tprs)
      .sort(([a], [b]) => a.localeCompare(b))
    const best = contenders.map(([, entry]) => {
      const top = [...entry.tprs!].sort((a, b) => b - a).slice(0, 4)
      return { count: top.length, sum: top.reduce((sum, tpr) => sum + tpr, 0), lowest: top[3] ?? 0 }
    })
    return {
      category,
      categoryTag,
      contenders,
      best,
      baseKeys: Int32Array.from(best, ({ count, sum }, index) => standingsKey(count, sum, index, best.length)),
      keys: new Int32Array(best.length),
      indexOf: new Map(contenders.map(([id], index) => [id, index])),
      excluded: new Set(config?.excluded ?? []),
      kenya1Options: kenya1 ? kenya1.candidates.map(c => [c.fide_id, c.p] as [string, number]) : null,
      kenya1Fixed: config?.kenyaNumber1 ?? null,
      juniorFixed: config?.juniorChampion ?? null,
      juniorOptions: contenders.map(([id, entry]) => [id, entry.p_junior_title ?? 0] as [string, number]),
      counts: new Map<string, number>(),
    }
  })

  for (let sim = 0; sim < SIMS; sim++) {
    const results = new Map<string, { tpr: number; section: LiveCategory }>()
    for (const run of runs) {
      playOut(run, sim, total)
      const { field } = run
      for (const { id, index: i, left, walkover } of run.playing) {
        if (uniform(sim, (VOID << 8) | field.tag, field.snr[i], 0) < walkover * left / total) continue
        if (run.games[i] === 0) continue
        results.set(id, { tpr: performance(run.opponents[i], run.games[i], run.gamePoints[i]), section: field.section })
      }
    }

    const takenByLadies = new Set<string>()
    for (const category of categories) {
      const kenya1Draw = uniform(sim, (KENYA1 << 8) | category.categoryTag, 0, 0)
      const juniorDraw = uniform(sim, (JUNIOR << 8) | category.categoryTag, 0, 0)
      const kenya1 = category.kenya1Options ? pick(kenya1Draw, category.kenya1Options) : category.kenya1Fixed
      const junior = category.juniorFixed ?? pick(juniorDraw, category.juniorOptions)

      const { best, keys } = category
      keys.set(category.baseKeys)
      for (const [id, result] of results) {
        const index = category.indexOf.get(id)
        if (index === undefined || (category.category === 'open' && result.section !== 'open')) continue
        const { count, sum, lowest } = best[index]
        keys[index] = count < 4
          ? standingsKey(count + 1, sum + result.tpr, index, best.length)
          : standingsKey(4, sum + Math.max(result.tpr - lowest, 0), index, best.length)
      }
      keys.sort()

      const qualified = new Set([kenya1, junior].filter((id): id is string => id !== null))
      let open = SPOTS + (kenya1 !== null && kenya1 === junior ? 1 : 0)
      for (const key of keys) {
        const id = category.contenders[key % best.length][0]
        if (open === 0) break
        if (qualified.has(id) || category.excluded.has(id)) continue
        if (category.category === 'open' && takenByLadies.has(id)) continue
        qualified.add(id)
        open--
      }
      for (const id of qualified) {
        category.counts.set(id, (category.counts.get(id) ?? 0) + 1)
        if (category.category === 'ladies') takenByLadies.add(id)
      }
    }
  }

  const odds = { open: {}, ladies: {} } as OddsByCategory
  for (const category of categories) {
    for (const [id] of category.contenders) {
      odds[category.category][id] = (category.counts.get(id) ?? 0) / SIMS
    }
  }
  return odds
}

// The odds only change when a result does, not every time the standings are refreshed, and the odds
// after a round only depend on the results up to it and the next round's pairings.
let cache: { key: string; odds: LiveOdds } | null = null
let roundCache = new Map<string, OddsByCategory>()

function resultsKey(data: LiveStandings, round: number | null): string {
  return JSON.stringify(CATEGORY_ORDER.map(section => data.sections[section]?.field?.map(player =>
    player.results
      .filter(result => round === null || result.round <= round + 1)
      .map(result => round === null || result.round <= round ? result : { ...result, score: null })
  )))
}

export function getLiveOdds(data: LiveStandings): LiveOdds | null {
  if (forecast.season !== Number(data.updated_at.slice(0, 4))) return null
  const key = resultsKey(data, null)
  if (cache?.key === key) return cache.odds

  try {
    const sections = fields(data)
    if (sections.length === 0) return null
    const completed = Math.max(...Object.values(data.sections).map(section => section?.completed_round ?? 0))
    const rounds = new Map<string, OddsByCategory>()
    const afterRound = (round: number) => {
      const roundKey = `${round}:${resultsKey(data, round)}`
      const odds = roundCache.get(roundKey) ?? simulate(data, sections, round)
      rounds.set(roundKey, odds)
      return odds
    }
    const odds: LiveOdds = {
      current: simulate(data, sections, null),
      start: afterRound(0),
      rounds: Array.from({ length: completed }, (_, index) => afterRound(index + 1)),
    }
    roundCache = rounds
    cache = { key, odds }
    return odds
  } catch (error) {
    console.error('live_odds_failed', error)
    return null
  }
}
