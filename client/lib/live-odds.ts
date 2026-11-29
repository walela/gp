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

export type Outcome = 'win' | 'draw' | 'loss'
// A game's results and the points each is worth, best first.
const OUTCOMES: Array<[Outcome, number]> = [['win', 1], ['draw', 0.5], ['loss', 0]]
// Sure to qualify, or sure to miss out, however the games still being played go.
export type Settled = 'in' | 'out'

export interface OutcomeOdds {
  odds: number
  settled: Settled | null
}

export type OddsByCategory = Record<LiveCategory, Record<string, number>>
export type SettledByCategory = Record<LiveCategory, Record<string, Settled>>
export type OutcomesByCategory = Record<LiveCategory, Record<string, Record<Outcome, OutcomeOdds>>>

export interface LiveOdds {
  current: OddsByCategory
  // Odds once round 1 was paired, before any results: everyone playing is known to be there.
  start: OddsByCategory
  // Odds after each completed round, starting with round 1.
  rounds: OddsByCategory[]
  // Once the last round is paired: who is settled, and each contender's odds after each result of
  // their last game. Settled assumes the games are played, so a walkover can still undo it.
  settled: SettledByCategory
  outcomes: OutcomesByCategory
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

// Everyone `pick` can return.
function possible(options: Array<[string, number]>): Array<string | null> {
  const ids: Array<string | null> = options.filter(([, p]) => p > 0).map(([id]) => id)
  return options.reduce((total, [, p]) => total + p, 0) < 1 - 1e-9 ? [...ids, null] : ids
}

// How many of the first `count` sorted keys are below `key`.
function lowerBound(keys: Int32Array, count: number, key: number): number {
  let low = 0
  let high = count
  while (low < high) {
    const middle = (low + high) >> 1
    if (keys[middle] < key) low = middle + 1
    else high = middle
  }
  return low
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

interface Result {
  tpr: number
  section: LiveCategory
}

interface Category {
  category: LiveCategory
  tag: number
  ids: string[]
  best: Array<{ count: number; sum: number; lowest: number }>
  baseKeys: Int32Array
  // 0 for players excluded from the standings places.
  allowed: Uint8Array
  indexOf: Map<string, number>
  kenya1Options: Array<[string, number]> | null
  kenya1Fixed: string | null
  juniorOptions: Array<[string, number]>
  juniorFixed: string | null
  qualified: Map<string, number>
  // The sim's standings: keys by contender, who can take a place, and their keys in order.
  keys: Int32Array
  sorted: Int32Array
  eligible: Uint8Array
  ahead: Int32Array
  eligibleCount: number
  open: number
}

function categoryStates(): Category[] {
  return CATEGORY_ORDER.map((category, tag) => {
    const { players: entries, kenya1 } = forecast.categories[category]
    const config = getQualifierConfig(forecast.season, category)
    const excluded = new Set(config?.excluded ?? [])
    const contenders = Object.entries(entries)
      .filter(([, entry]) => entry.status === 'forecast' && entry.tprs)
      .sort(([a], [b]) => a.localeCompare(b))
    const best = contenders.map(([, entry]) => {
      const top = [...entry.tprs!].sort((a, b) => b - a).slice(0, 4)
      return { count: top.length, sum: top.reduce((sum, tpr) => sum + tpr, 0), lowest: top[3] ?? 0 }
    })
    const n = contenders.length
    return {
      category,
      tag,
      ids: contenders.map(([id]) => id),
      best,
      baseKeys: Int32Array.from(best, ({ count, sum }, index) => standingsKey(count, sum, index, n)),
      allowed: Uint8Array.from(contenders, ([id]) => excluded.has(id) ? 0 : 1),
      indexOf: new Map(contenders.map(([id], index) => [id, index])),
      kenya1Options: kenya1 ? kenya1.candidates.map(c => [c.fide_id, c.p] as [string, number]) : null,
      kenya1Fixed: config?.kenyaNumber1 ?? null,
      juniorOptions: contenders.map(([id, entry]) => [id, entry.p_junior_title ?? 0] as [string, number]),
      juniorFixed: config?.juniorChampion ?? null,
      qualified: new Map<string, number>(),
      keys: new Int32Array(n),
      sorted: new Int32Array(n),
      eligible: new Uint8Array(n),
      ahead: new Int32Array(n),
      eligibleCount: 0,
      open: SPOTS,
    }
  })
}

// The Open standings only count Open games; the Ladies standings count women's games in either section.
function countsIn(category: Category, section: LiveCategory): boolean {
  return category.category === 'ladies' || section === 'open'
}

function keyWith(category: Category, index: number, tpr: number): number {
  const { count, sum, lowest } = category.best[index]
  const n = category.best.length
  return count < 4
    ? standingsKey(count + 1, sum + tpr, index, n)
    : standingsKey(4, sum + Math.max(tpr - lowest, 0), index, n)
}

// Ranks the category on a sim's results and returns who qualifies, leaving the standings on the
// category. Kenya #1 and the junior champion go first, then the standings, skipping anyone `taken`.
function qualify(
  category: Category,
  results: Map<string, Result>,
  kenya1: string | null,
  junior: string | null,
  taken: Set<string>
): Set<string> {
  const { ids, keys, sorted, eligible, ahead } = category
  keys.set(category.baseKeys)
  for (const [id, result] of results) {
    const index = category.indexOf.get(id)
    if (index !== undefined && countsIn(category, result.section)) keys[index] = keyWith(category, index, result.tpr)
  }
  sorted.set(keys)
  sorted.sort()
  eligible.set(category.allowed)
  for (const id of [kenya1, junior, ...taken]) {
    const index = id === null ? undefined : category.indexOf.get(id)
    if (index !== undefined) eligible[index] = 0
  }
  const qualified = new Set([kenya1, junior].filter((id): id is string => id !== null))
  category.open = SPOTS + (kenya1 !== null && kenya1 === junior ? 1 : 0)
  category.eligibleCount = 0
  for (const key of sorted) {
    const index = key % ids.length
    if (!eligible[index]) continue
    if (category.eligibleCount < category.open) qualified.add(ids[index])
    ahead[category.eligibleCount++] = key
  }
  return qualified
}

// A contender's game in the last round: their TPR after a win, draw or loss, the opponent's TPR after
// each of those results when the opponent is a contender too, and the sims they qualify in after each
// result, by category.
interface LastGame {
  id: string
  section: LiveCategory
  tprs: number[]
  opponent: string | null
  opponentTprs: number[]
  qualified: Int32Array[]
}

function lastGames(runs: SectionRun[]): LastGame[] {
  const games: LastGame[] = []
  for (const { field, start, playing } of runs) {
    const tprs = (i: number, j: number, flip: boolean) => OUTCOMES.map(([, points]) => performance(
      start.opponents[i] + field.tprRating[j],
      start.games[i] + 1,
      start.gamePoints[i] + (flip ? 1 - points : points)
    ))
    const contender = new Map(playing.map(({ index, id }) => [index, id]))
    for (let k = 0; k < start.boards.length; k += 2) {
      const [a, b] = [start.boards[k], start.boards[k + 1]]
      for (const [i, j] of [[a, b], [b, a]]) {
        const id = contender.get(i)
        if (id === undefined) continue
        const opponent = contender.get(j) ?? null
        games.push({
          id,
          section: field.section,
          tprs: tprs(i, j, false),
          opponent,
          opponentTprs: opponent === null ? [] : tprs(j, i, true),
          qualified: CATEGORY_ORDER.map(() => new Int32Array(OUTCOMES.length)),
        })
      }
    }
  }
  return games
}

// Whether a contender qualifies in the sim after the given result of their last game, from the
// standings `qualify` left: only their own and their opponent's places change.
function qualifiesAfter(
  category: Category,
  game: LastGame,
  outcome: number,
  results: Map<string, Result>,
  [kenya1, junior]: [string | null, string | null]
): boolean {
  if (game.id === kenya1 || game.id === junior) return true
  const x = category.indexOf.get(game.id)!
  if (!category.eligible[x]) return false
  const key = keyWith(category, x, game.tprs[outcome])
  let ahead = lowerBound(category.ahead, category.eligibleCount, key) - (category.keys[x] < key ? 1 : 0)
  const z = game.opponent !== null && results.has(game.opponent) ? category.indexOf.get(game.opponent) : undefined
  if (z !== undefined && category.eligible[z]) {
    if (category.keys[z] < key) ahead--
    if (keyWith(category, z, game.opponentTprs[outcome]) < key) ahead++
  }
  return ahead < category.open
}

function countOutcomes(
  games: LastGame[],
  categories: Category[],
  results: Map<string, Result>,
  named: Array<[string | null, string | null]>
) {
  const [ladies, open] = categories
  const rerank: Array<[LastGame, number]> = []
  for (const game of games) {
    for (const category of categories) {
      if (!category.indexOf.has(game.id) || !countsIn(category, game.section)) continue
      // A woman's result can change who the Ladies take, and so who is left for the Open places.
      const viaLadies = category === open && [game.id, game.opponent].some(id => id !== null && ladies.indexOf.has(id))
      for (let outcome = 0; outcome < OUTCOMES.length; outcome++) {
        if (viaLadies) rerank.push([game, outcome])
        else if (qualifiesAfter(category, game, outcome, results, named[category.tag])) game.qualified[category.tag][outcome]++
      }
    }
  }
  for (const [game, outcome] of rerank) {
    const changed = new Map(results)
    changed.set(game.id, { tpr: game.tprs[outcome], section: game.section })
    if (game.opponent !== null && results.has(game.opponent)) {
      changed.set(game.opponent, { tpr: game.opponentTprs[outcome], section: game.section })
    }
    const taken = qualify(ladies, changed, ...named[ladies.tag], new Set())
    if (qualify(open, changed, ...named[open.tag], taken).has(game.id)) game.qualified[open.tag][outcome]++
  }
}

// The last round's standings: each contender's key with their result so far, or after each result of
// the game they're playing, and that game's opponent when the opponent is a contender too.
interface LastStandings {
  key: Int32Array
  outcomeKeys: Int32Array
  playing: Uint8Array
  opponent: Int32Array
}

function lastStandings(category: Category, runs: SectionRun[], games: LastGame[]): LastStandings {
  const n = category.ids.length
  const standings: LastStandings = {
    key: Int32Array.from(category.baseKeys),
    outcomeKeys: new Int32Array(n * OUTCOMES.length),
    playing: new Uint8Array(n),
    opponent: new Int32Array(n).fill(-1),
  }
  for (const { field, start, playing } of runs) {
    if (!countsIn(category, field.section)) continue
    for (const { id, index: i } of playing) {
      const index = category.indexOf.get(id)
      if (index === undefined || start.games[i] === 0) continue
      standings.key[index] = keyWith(category, index, performance(start.opponents[i], start.games[i], start.gamePoints[i]))
    }
  }
  for (const game of games) {
    const index = category.indexOf.get(game.id)
    if (index === undefined || !countsIn(category, game.section)) continue
    standings.playing[index] = 1
    game.tprs.forEach((tpr, outcome) => { standings.outcomeKeys[index * OUTCOMES.length + outcome] = keyWith(category, index, tpr) })
    standings.opponent[index] = (game.opponent !== null ? category.indexOf.get(game.opponent) : undefined) ?? -1
  }
  return standings
}

// Whether contender x, with `key`, is sure to qualify or sure to miss out over every result still to
// come and everyone who could still be Kenya #1 or junior champion. `outcome` is x's own last result
// (-1 when it's in), which also fixes their opponent's. `mayLeave` marks women who might take a Ladies
// place instead: they can finish ahead of x but can't be relied on to.
function settle(
  category: Category,
  standings: LastStandings,
  x: number,
  key: number,
  outcome: number,
  mayLeave: Uint8Array,
  kenya1s: Array<string | null>,
  juniors: Array<string | null>
): Settled | null {
  const { ids } = category
  const results = OUTCOMES.length
  let always = true
  let never = true
  for (const kenya1 of kenya1s) {
    for (const junior of juniors) {
      if (ids[x] === kenya1 || ids[x] === junior) {
        never = false
        continue
      }
      if (!category.allowed[x]) {
        always = false
        continue
      }
      const ahead = (y: number, result: number, worst: boolean) =>
        category.allowed[y] === 1 && ids[y] !== kenya1 && ids[y] !== junior && (worst || !mayLeave[y]) &&
        (result < 0 ? standings.key[y] : standings.outcomeKeys[y * results + result]) < key ? 1 : 0
      let most = 0
      let least = 0
      for (let y = 0; y < ids.length; y++) {
        if (y === x) continue
        const z = standings.playing[y] ? standings.opponent[y] : -1
        if (!standings.playing[y]) {
          most += ahead(y, -1, true)
          least += ahead(y, -1, false)
        } else if (z === x) {
          most += ahead(y, results - 1 - outcome, true)
          least += ahead(y, results - 1 - outcome, false)
        } else if (z < 0) {
          most += ahead(y, 0, true)
          least += ahead(y, results - 1, false)
        } else if (y < z) {
          let high = 0
          let low = 2
          for (let result = 0; result < results; result++) {
            high = Math.max(high, ahead(y, result, true) + ahead(z, results - 1 - result, true))
            low = Math.min(low, ahead(y, result, false) + ahead(z, results - 1 - result, false))
          }
          most += high
          least += low
        }
      }
      const open = SPOTS + (kenya1 !== null && kenya1 === junior ? 1 : 0)
      if (most >= open) always = false
      if (least < open) never = false
    }
  }
  return always ? 'in' : never ? 'out' : null
}

interface Simulation {
  odds: OddsByCategory
  settled: SettledByCategory
  outcomes: OutcomesByCategory
}

// round null uses every game played so far, including the round in progress.
function simulate(data: LiveStandings, sections: Field[], round: number | null): Simulation {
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

  const categories = categoryStates()
  const last = round === null && runs.every(run => run.start.firstRound > total) ? lastGames(runs) : null
  const nobody = new Set<string>()

  for (let sim = 0; sim < SIMS; sim++) {
    const results = new Map<string, Result>()
    for (const run of runs) {
      playOut(run, sim, total)
      const { field } = run
      for (const { id, index: i, left, walkover } of run.playing) {
        if (uniform(sim, (VOID << 8) | field.tag, field.snr[i], 0) < walkover * left / total) continue
        if (run.games[i] === 0) continue
        results.set(id, { tpr: performance(run.opponents[i], run.games[i], run.gamePoints[i]), section: field.section })
      }
    }

    let taken = nobody
    const named: Array<[string | null, string | null]> = []
    for (const category of categories) {
      const kenya1Draw = uniform(sim, (KENYA1 << 8) | category.tag, 0, 0)
      const juniorDraw = uniform(sim, (JUNIOR << 8) | category.tag, 0, 0)
      const kenya1 = category.kenya1Options ? pick(kenya1Draw, category.kenya1Options) : category.kenya1Fixed
      const junior = category.juniorFixed ?? pick(juniorDraw, category.juniorOptions)
      named.push([kenya1, junior])
      const qualified = qualify(category, results, kenya1, junior, taken)
      for (const id of qualified) category.qualified.set(id, (category.qualified.get(id) ?? 0) + 1)
      if (category.category === 'ladies') taken = qualified
    }
    if (last) countOutcomes(last, categories, results, named)
  }

  const odds = { open: {}, ladies: {} } as OddsByCategory
  const settled = { open: {}, ladies: {} } as SettledByCategory
  const outcomes = { open: {}, ladies: {} } as OutcomesByCategory
  for (const category of categories) {
    for (const id of category.ids) odds[category.category][id] = (category.qualified.get(id) ?? 0) / SIMS
  }
  if (!last) return { odds, settled, outcomes }

  const [ladies] = categories
  for (const category of categories) {
    const standings = lastStandings(category, runs, last)
    const kenya1s = category.kenya1Options ? possible(category.kenya1Options) : [category.kenya1Fixed]
    const juniors = category.juniorFixed ? [category.juniorFixed] : possible(category.juniorOptions)
    const mayLeave = Uint8Array.from(category.ids, id => category !== ladies && ladies.indexOf.has(id) ? 1 : 0)
    // For each contender, settled after each result of their last game, or with their result as it is.
    const byOutcome = category.ids.map((_, x) => {
      if (mayLeave[x]) return null
      return standings.playing[x]
        ? OUTCOMES.map((_, outcome) =>
          settle(category, standings, x, standings.outcomeKeys[x * OUTCOMES.length + outcome], outcome, mayLeave, kenya1s, juniors))
        : [settle(category, standings, x, standings.key[x], -1, mayLeave, kenya1s, juniors)]
    })
    category.ids.forEach((id, x) => {
      const states = byOutcome[x]
      if (!states || states[0] === null || states.some(state => state !== states[0])) return
      settled[category.category][id] = states[0]
      odds[category.category][id] = states[0] === 'in' ? 1 : 0
    })
    for (const game of last) {
      const x = category.indexOf.get(game.id)
      if (x === undefined || !countsIn(category, game.section)) continue
      outcomes[category.category][game.id] = Object.fromEntries(OUTCOMES.map(([name], outcome) => [name, {
        odds: game.qualified[category.tag][outcome] / SIMS,
        settled: byOutcome[x]?.[outcome] ?? null,
      }])) as Record<Outcome, OutcomeOdds>
    }
  }
  return { odds, settled, outcomes }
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
      const odds = roundCache.get(roundKey) ?? simulate(data, sections, round).odds
      rounds.set(roundKey, odds)
      return odds
    }
    const current = simulate(data, sections, null)
    const odds: LiveOdds = {
      current: current.odds,
      start: afterRound(0),
      rounds: Array.from({ length: completed }, (_, index) => afterRound(index + 1)),
      settled: current.settled,
      outcomes: current.outcomes,
    }
    roundCache = rounds
    cache = { key, odds }
    return odds
  } catch (error) {
    console.error('live_odds_failed', error)
    return null
  }
}
