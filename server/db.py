import sqlite3
import logging
import math
import os
from collections import defaultdict
from typing import Dict, List, Optional, Tuple, Any

from server import REPO_ROOT
from server.players.player_eligibility import is_gp_eligible_player
from server.players.player_names import clean_player_name, format_player_name, player_name_key
from server.tournaments.tournament_metadata import infer_location, infer_rounds, infer_short_name

logger = logging.getLogger(__name__)


def round_half_up(value: float) -> int:
    """Round positive ranking averages the same way spreadsheets do."""
    return math.floor(value + 0.5)


AVERAGE_COLUMNS = ("best_2", "best_3", "best_4")


def tied_averages(rankings: List[Dict]) -> Dict[str, set]:
    """Whole-point averages shared by players whose exact averages differ, per column."""
    tied = {}
    for column in AVERAGE_COLUMNS:
        exact = {}
        for row in rankings:
            if row[column]:
                exact.setdefault(round_half_up(row[column]), set()).add(row[column])
        tied[column] = {point for point, values in exact.items() if len(values) > 1}
    return tied


def show_averages(row: Dict, tied: Optional[Dict[str, set]] = None) -> Dict:
    """A ranking row with averages in whole points, or to one decimal where `tied` says that breaks a tie.
    The row's `tied` lists the columns given a decimal, since JSON drops a trailing .0."""
    row = dict(row, tied=[])
    for column in AVERAGE_COLUMNS:
        if row[column]:
            point = round_half_up(row[column])
            if tied and point in tied[column]:
                row[column] = math.floor(row[column] * 10 + 0.5) / 10
                row["tied"].append(column)
            else:
                row[column] = point
    return row


class Database:
    def __init__(self, db_file: str = None):
        # Use DB_PATH env var if set (for Fly.io), otherwise use default
        if db_file is None:
            db_file = os.environ.get('DB_PATH', str(REPO_ROOT / 'gp_tracker.db'))
        self.db_file = db_file
        self._init_db()
    
    def _init_db(self):
        """Initialize database schema."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            
            # Create tournaments table
            c.execute('''
                CREATE TABLE IF NOT EXISTS tournaments (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    start_date DATE,
                    end_date DATE,
                    short_name TEXT,
                    location TEXT,
                    rounds INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            existing_columns = {row[1] for row in c.execute('PRAGMA table_info(tournaments)')}
            if 'short_name' not in existing_columns:
                c.execute('ALTER TABLE tournaments ADD COLUMN short_name TEXT')
                existing_columns.add('short_name')
            if 'location' not in existing_columns:
                c.execute('ALTER TABLE tournaments ADD COLUMN location TEXT')
            if 'rounds' not in existing_columns:
                c.execute('ALTER TABLE tournaments ADD COLUMN rounds INTEGER')
            if 'section' not in existing_columns:
                c.execute("ALTER TABLE tournaments ADD COLUMN section TEXT DEFAULT 'open'")
            if 'source_id' not in existing_columns:
                c.execute('ALTER TABLE tournaments ADD COLUMN source_id TEXT')
            
            # Create players table
            c.execute('''
                CREATE TABLE IF NOT EXISTS players (
                    id INTEGER PRIMARY KEY,
                    fide_id TEXT,
                    name TEXT NOT NULL,
                    federation TEXT,
                    gender TEXT
                )
            ''')

            # Add gender column if missing
            player_columns = {row[1] for row in c.execute('PRAGMA table_info(players)')}
            if 'gender' not in player_columns:
                c.execute('ALTER TABLE players ADD COLUMN gender TEXT')
            
            # Create results table
            c.execute('''
                CREATE TABLE IF NOT EXISTS results (
                    tournament_id TEXT,
                    player_id INTEGER,
                    rating INTEGER,
                    points REAL,
                    tpr INTEGER,
                    has_walkover BOOLEAN,
                    start_rank INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (tournament_id) REFERENCES tournaments(id),
                    FOREIGN KEY (player_id) REFERENCES players(id),
                    PRIMARY KEY (tournament_id, player_id)
                )
            ''')
            result_columns = {row[1] for row in c.execute('PRAGMA table_info(results)')}
            if 'rating_change' not in result_columns:
                c.execute('ALTER TABLE results ADD COLUMN rating_change REAL')
            
            # Create player_rankings table
            c.execute('''
                CREATE TABLE IF NOT EXISTS player_rankings (
                    player_id INTEGER,
                    name TEXT NOT NULL,
                    fide_id TEXT,
                    rating INTEGER,
                    tournaments_played INTEGER,
                    best_1 REAL,
                    tournament_1 TEXT,
                    best_2 REAL,
                    best_3 REAL,
                    best_4 REAL,
                    season INTEGER,
                    gender TEXT,
                    PRIMARY KEY (player_id, season),
                    FOREIGN KEY (player_id) REFERENCES players(id)
                )
            ''')

            # Add columns if missing
            ranking_columns = {row[1] for row in c.execute('PRAGMA table_info(player_rankings)')}
            if 'season' not in ranking_columns:
                c.execute('ALTER TABLE player_rankings ADD COLUMN season INTEGER')
            if 'gender' not in ranking_columns:
                c.execute('ALTER TABLE player_rankings ADD COLUMN gender TEXT')
            if 'rank' not in ranking_columns:
                c.execute('ALTER TABLE player_rankings ADD COLUMN rank INTEGER')
            if 'previous_rank' not in ranking_columns:
                c.execute('ALTER TABLE player_rankings ADD COLUMN previous_rank INTEGER')

            c.execute('''
                CREATE TABLE IF NOT EXISTS ranking_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_time TEXT NOT NULL,
                    player_id INTEGER NOT NULL,
                    fide_id TEXT,
                    rank INTEGER NOT NULL,
                    tournaments_played INTEGER,
                    best_4 REAL,
                    FOREIGN KEY (player_id) REFERENCES players(id)
                )
            ''')
            snapshot_columns = {row[1] for row in c.execute('PRAGMA table_info(ranking_snapshots)')}
            if 'tournaments_played' not in snapshot_columns:
                c.execute('ALTER TABLE ranking_snapshots ADD COLUMN tournaments_played INTEGER')
            if 'best_4' not in snapshot_columns:
                c.execute('ALTER TABLE ranking_snapshots ADD COLUMN best_4 REAL')
            if 'season' not in snapshot_columns:
                c.execute('ALTER TABLE ranking_snapshots ADD COLUMN season INTEGER')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ranking_snapshots_time ON ranking_snapshots(snapshot_time)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ranking_snapshots_player ON ranking_snapshots(player_id)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ranking_snapshots_season ON ranking_snapshots(season)')

            # Performance indexes
            c.execute('CREATE INDEX IF NOT EXISTS idx_results_tournament_id ON results(tournament_id)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_results_tournament_tpr ON results(tournament_id, tpr DESC)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_players_fide_id ON players(fide_id)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_tournaments_start_date ON tournaments(start_date)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_player_rankings_season ON player_rankings(season)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_player_rankings_season_gender ON player_rankings(season, gender)')

            conn.commit()
    
    def save_tournament(
        self,
        tournament_id: str,
        tournament_name: str,
        results: List[Any],
        *,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        short_name: Optional[str] = None,
        location: Optional[str] = None,
        rounds: Optional[int] = None,
        section: str = "open",
        source_id: Optional[str] = None,
    ):
        """Save tournament data and results."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            inferred_location = location or infer_location(tournament_name)
            inferred_rounds = rounds or infer_rounds(tournament_name)
            inferred_short_name = infer_short_name(tournament_name)
            resolved_short_name = short_name or inferred_short_name or tournament_name

            c.execute(
                '''
                INSERT INTO tournaments (id, name, start_date, end_date, short_name, location, rounds, section, source_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    start_date = COALESCE(excluded.start_date, tournaments.start_date),
                    end_date = COALESCE(excluded.end_date, tournaments.end_date),
                    short_name = COALESCE(excluded.short_name, tournaments.short_name),
                    location = COALESCE(excluded.location, tournaments.location),
                    rounds = COALESCE(excluded.rounds, tournaments.rounds),
                    section = COALESCE(excluded.section, tournaments.section),
                    source_id = COALESCE(excluded.source_id, tournaments.source_id)
                ''',
                (
                    tournament_id,
                    tournament_name,
                    start_date,
                    end_date,
                    resolved_short_name,
                    inferred_location,
                    inferred_rounds,
                    section,
                    source_id,
                ),
            )

            # If saving a ladies section, mark all players as female
            is_ladies_section = section == "ladies"

            players_by_name_key: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for row in c.execute('SELECT id, name, fide_id FROM players').fetchall():
                players_by_name_key[player_name_key(row['name'])].append(dict(row))
            # Two entrants in one tournament are never the same player, even if
            # their names match.
            claimed_player_ids = set()
            # On a re-scrape, an ambiguous name resolves to whoever already holds
            # a result in this tournament.
            existing_entrant_ids = {
                row[0] for row in c.execute(
                    'SELECT player_id FROM results WHERE tournament_id = ?', (tournament_id,)
                ).fetchall()
            }

            for result in results:
                if hasattr(result, "player"):
                    player_obj = result.player
                    result_dict = {
                        "player": {
                            "name": getattr(player_obj, "name", None),
                            "fide_id": getattr(player_obj, "fide_id", None),
                            "federation": getattr(player_obj, "federation", None),
                            "rating": getattr(player_obj, "rating", None),
                            "gender": getattr(player_obj, "gender", None),
                        },
                        "points": getattr(result, "points", None),
                        "tpr": getattr(result, "tpr", None),
                        "has_walkover": getattr(result, "has_walkover", False),
                        "start_rank": getattr(result, "start_rank", None),
                        "rating_change": getattr(result, "rating_change", None),
                        "rating": getattr(result, "rating", None),
                        "result_status": getattr(result, "result_status", None),
                    }
                else:
                    result_dict = result

                player_data = result_dict.get("player", {})
                player_fide_id = player_data.get("fide_id")
                player_name = clean_player_name(player_data.get("name") or "")
                player_federation = player_data.get("federation")
                player_gender = 'F' if is_ladies_section else player_data.get("gender")
                player_rating = result_dict.get("rating") or player_data.get("rating")
                points = result_dict.get("points")
                tpr = result_dict.get("tpr")
                has_walkover = bool(result_dict.get("has_walkover", False))
                start_rank = result_dict.get("start_rank")
                rating_change = result_dict.get("rating_change")
                result_status = result_dict.get("result_status")

                if not player_name:
                    logger.warning("Skipping result without player name for tournament %s", tournament_id)
                    continue

                player_db_id = None

                if player_fide_id:
                    c.execute('SELECT id FROM players WHERE fide_id = ?', (player_fide_id,))
                    existing_player = c.fetchone()
                    if existing_player:
                        player_db_id = existing_player[0]

                name_key = player_name_key(player_name)
                if player_db_id is None:
                    # A FIDE ID result may only claim an unrated record: two
                    # different FIDE IDs are two different players.
                    name_match = self._match_player_by_name(
                        players_by_name_key[name_key],
                        player_name,
                        claimed_player_ids,
                        existing_entrant_ids,
                        unrated_only=bool(player_fide_id),
                    )
                    if name_match:
                        player_db_id = name_match["id"]
                        if player_fide_id:
                            c.execute('UPDATE players SET fide_id = ? WHERE id = ?', (player_fide_id, player_db_id))
                            name_match["fide_id"] = player_fide_id

                if player_db_id is None:
                    display_name = format_player_name(player_name)
                    c.execute(
                        '''
                        INSERT INTO players (fide_id, name, federation, gender)
                        VALUES (?, ?, ?, ?)
                        ''',
                        (player_fide_id, display_name, player_federation, player_gender),
                    )
                    player_db_id = c.lastrowid
                    players_by_name_key[name_key].append(
                        {"id": player_db_id, "name": display_name, "fide_id": player_fide_id}
                    )
                elif player_gender == 'F':
                    # Ladies-section membership or a source sex marker establishes
                    # eligibility for the Ladies rankings without removing the
                    # player's Open ranking eligibility.
                    c.execute('UPDATE players SET gender = ? WHERE id = ?', ('F', player_db_id))

                c.execute(
                    '''
                    INSERT INTO results
                    (tournament_id, player_id, rating, points, tpr, has_walkover, start_rank, rating_change, result_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tournament_id, player_id) DO UPDATE SET
                        rating = excluded.rating,
                        points = excluded.points,
                        tpr = excluded.tpr,
                        has_walkover = excluded.has_walkover,
                        start_rank = COALESCE(excluded.start_rank, results.start_rank),
                        rating_change = COALESCE(excluded.rating_change, results.rating_change),
                        result_status = COALESCE(excluded.result_status, results.result_status)
                    ''',
                    (
                        tournament_id,
                        player_db_id,
                        player_rating,
                        points,
                        tpr,
                        has_walkover,
                        start_rank,
                        rating_change,
                        result_status,
                    ),
                )
                claimed_player_ids.add(player_db_id)

            conn.commit()

    @staticmethod
    def _match_player_by_name(
        candidates: List[Dict[str, Any]],
        name: str,
        exclude_ids: set,
        preferred_ids: set,
        unrated_only: bool,
    ) -> Optional[Dict[str, Any]]:
        """Return the one existing player a name refers to, or None if absent or ambiguous."""
        candidates = [
            p for p in candidates
            if p["id"] not in exclude_ids and not (unrated_only and p["fide_id"])
        ]
        if len(candidates) > 1:
            candidates = [p for p in candidates if p["id"] in preferred_ids] or candidates
        if len(candidates) > 1:
            wanted = format_player_name(name).lower()
            candidates = [p for p in candidates if p["name"].lower() == wanted]
            if len(candidates) != 1:
                logger.warning("Ambiguous player name %r; creating a new player record", name)
        return candidates[0] if len(candidates) == 1 else None

    def get_all_tournaments(self, season: Optional[int] = None) -> List[Dict]:
        """Get all tournaments, optionally filtered by season."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            query = '''
                SELECT
                    id,
                    name,
                    start_date,
                    end_date,
                    short_name,
                    location,
                    rounds,
                    section
                FROM tournaments
            '''
            params = []
            if season:
                query += ' WHERE strftime("%Y", start_date) = ?'
                params.append(str(season))
            query += ' ORDER BY start_date DESC, name DESC'

            c.execute(query, params)
            return [dict(row) for row in c.fetchall()]
    
    def get_tournament(self, tournament_id: str, include_ineligible: bool = False) -> Optional[Dict]:
        """Get tournament details and results."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            
            # Get tournament name and dates
            c.execute(
                '''
                SELECT name, start_date, end_date, short_name, location, rounds, section, source_id
                FROM tournaments
                WHERE id = ?
                ''',
                (tournament_id,),
            )
            tournament_row = c.fetchone()
            if not tournament_row:
                return None  # Tournament not found
            tournament_name = tournament_row['name']
            start_date = tournament_row['start_date']
            end_date = tournament_row['end_date']
            short_name = tournament_row['short_name']
            location = tournament_row['location']
            rounds = tournament_row['rounds']
            section = tournament_row['section'] if 'section' in tournament_row.keys() else 'open'
            source_id = tournament_row['source_id'] if 'source_id' in tournament_row.keys() else None
            
            # Get results, joining players correctly
            try:
                c.execute('''
                    SELECT 
                        p.name, p.fide_id, p.federation,
                        r.rating, r.points, r.tpr, r.has_walkover, r.start_rank, r.result_status
                    FROM results r
                    JOIN players p ON r.player_id = p.id 
                    WHERE r.tournament_id = ?
                    ORDER BY r.tpr DESC
                ''', (tournament_id,))
            except sqlite3.OperationalError as e:
                # If start_rank column doesn't exist or can't be accessed, try without it
                if 'no such column: r.start_rank' in str(e):
                    logger.warning("start_rank column not found, using query without it")
                    c.execute('''
                        SELECT 
                            p.name, p.fide_id, p.federation,
                            r.rating, r.points, r.tpr, r.has_walkover, r.result_status
                        FROM results r
                        JOIN players p ON r.player_id = p.id 
                        WHERE r.tournament_id = ?
                        ORDER BY r.tpr DESC
                    ''', (tournament_id,))
                else:
                    raise
            
            results = []
            for row in c.fetchall():
                if not include_ineligible and not is_gp_eligible_player(row[1], row[0]):
                    continue

                # Check row structure based on length
                has_start_rank = len(row) > 8  # With result_status, we have at least 9 columns
                has_result_status = len(row) > 7  # Either 8 (without start_rank) or 9 columns
                
                result_data = {
                    'player': {
                        'name': row[0],
                        'fide_id': row[1],
                        'federation': row[2]
                    },
                    'rating': row[3],
                    'points': row[4],
                    'tpr': row[5],
                    'has_walkover': bool(row[6])
                }
                
                # Add result_status if available (should be in all new data)
                if has_result_status:
                    result_status_idx = 8 if has_start_rank else 7
                    result_data['result_status'] = row[result_status_idx]
                else:
                    result_data['result_status'] = 'valid'  # Default for old data
                
                # Add start_rank if available
                if has_start_rank:
                    result_data['start_rank'] = row[7]
                
                results.append(result_data)
            
            return {
                'name': tournament_name,
                'short_name': short_name,
                'start_date': start_date,
                'end_date': end_date,
                'location': location,
                'rounds': rounds,
                'section': section,
                'source_id': source_id,
                'results': results
            }
    
    def get_all_results(self, season: Optional[int] = None, section: Optional[str] = None) -> Dict[int, List]:
        """Get all results grouped by player, optionally filtered by season and section."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            query = '''
                SELECT
                    p.id AS player_id,
                    p.name AS player_name,
                    p.fide_id,
                    p.federation,
                    p.gender,
                    r.rating,
                    r.points,
                    r.tpr,
                    r.has_walkover,
                    r.start_rank,
                    r.result_status,
                    t.id AS tournament_id,
                    COALESCE(t.short_name, t.name) AS tournament_name,
                    t.start_date,
                    t.end_date,
                    t.location,
                    t.rounds,
                    t.section
                FROM results r
                JOIN players p ON r.player_id = p.id
                JOIN tournaments t ON r.tournament_id = t.id
                WHERE 1=1
            '''
            params = []
            if season:
                query += ' AND strftime("%Y", t.start_date) = ?'
                params.append(str(season))
            if section:
                query += ' AND t.section = ?'
                params.append(section)
            query += ' ORDER BY r.tpr DESC'

            c.execute(query, params)

            all_results: Dict[str, List] = {}
            for row in c.fetchall():
                player_db_id = row['player_id']
                all_results.setdefault(player_db_id, [])

                result_data = {
                    'player': {
                        'name': row['player_name'],
                        'fide_id': row['fide_id'],
                        'federation': row['federation'],
                        'rating': row['rating'],
                        'gender': row['gender'],
                    },
                    'points': row['points'],
                    'tpr': row['tpr'],
                    'has_walkover': bool(row['has_walkover']),
                    'start_rank': row['start_rank'],
                    'result_status': row['result_status'] or 'valid',
                    'tournament': {
                        'id': row['tournament_id'],
                        'name': row['tournament_name'],
                        'start_date': row['start_date'],
                        'end_date': row['end_date'],
                        'location': row['location'],
                        'rounds': row['rounds'],
                        'section': row['section'],
                    },
                }

                all_results[player_db_id].append(result_data)

            return all_results

    def get_all_player_rankings(self, season: Optional[int] = None, gender: Optional[str] = None) -> List[Dict]:
        """Get all player rankings from the pre-computed table, filtered by season and gender.

        Args:
            season: Filter by season year
            gender: 'F' for Ladies rankings, None for Open rankings (gender IS NULL)
        """
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            query = 'SELECT * FROM player_rankings WHERE 1=1'
            params = []

            if season:
                query += ' AND season = ?'
                params.append(season)

            if gender:
                # Ladies rankings: filter for female players
                query += ' AND gender = ?'
                params.append(gender.upper())
            else:
                # Open rankings: filter for NULL gender (Open section only)
                query += ' AND gender IS NULL'

            query += ' ORDER BY rank'
            c.execute(query, params)
            return [dict(row) for row in c.fetchall()]

    @staticmethod
    def _ranking_sort_key(ranking: tuple) -> Tuple[int, float]:
        """Cascading best-N priority for ranking tuples from _calculate_rankings_from_results."""
        # ranking: 4=tournaments_played, 5=best_1, 7=best_2, 8=best_3, 9=best_4
        tournaments_played = ranking[4]
        if tournaments_played >= 4 and ranking[9] > 0:
            return (4, ranking[9])
        if tournaments_played >= 3 and ranking[8] > 0:
            return (3, ranking[8])
        if tournaments_played >= 2 and ranking[7] > 0:
            return (2, ranking[7])
        if tournaments_played >= 1 and ranking[5] > 0:
            return (1, ranking[5])
        return (0, 0)

    @classmethod
    def _assign_ranks(cls, rankings: List[tuple]) -> List[tuple]:
        ordered = sorted(rankings, key=cls._ranking_sort_key, reverse=True)
        return [ranking + (rank,) for rank, ranking in enumerate(ordered, 1)]

    @staticmethod
    def _results_before(all_results: Dict[int, List], start_date: Optional[str]) -> Dict[int, List]:
        """Drop results from tournaments starting on or after start_date."""
        if start_date is None:
            return all_results
        return {
            player_id: [r for r in results if (r["tournament"]["start_date"] or "") < start_date]
            for player_id, results in all_results.items()
        }

    def get_available_seasons(self) -> List[int]:
        """Get list of seasons (years) that have tournament data."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute('''
                SELECT DISTINCT CAST(strftime('%Y', start_date) AS INTEGER) as season
                FROM tournaments
                WHERE start_date IS NOT NULL
                ORDER BY season DESC
            ''')
            return [row[0] for row in c.fetchall() if row[0]]

    def recalculate_rankings(self, season: Optional[int] = None):
        """Recalculate and store player rankings for specified season or all seasons.

        Creates two sets of rankings per season:
        - Open rankings (gender=NULL): Results from Open section tournaments only
        - Ladies rankings (gender='F'): Female players' results from all sections
        """
        seasons_to_process = [season] if season else self.get_available_seasons()

        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            # Clear rankings for seasons being recalculated
            if season:
                c.execute('DELETE FROM player_rankings WHERE season = ?', (season,))
            else:
                c.execute('DELETE FROM player_rankings')
            conn.commit()

        for current_season in seasons_to_process:
            # Open rankings use only Open section results; Ladies rankings use
            # female players' results from all sections.
            open_results = self.get_all_results(season=current_season, section='open')
            all_results = self.get_all_results(season=current_season)

            # previous_rank is each player's rank before the most recent event,
            # so rank changes reflect that event rather than recalculation history.
            latest_start_date = max(
                (r["tournament"]["start_date"] for results in all_results.values() for r in results
                 if r["tournament"]["start_date"]),
                default=None,
            )

            all_rankings = []
            for results, gender_filter in ((open_results, None), (all_results, 'F')):
                current = self._assign_ranks(
                    self._calculate_rankings_from_results(results, current_season, gender_filter)
                )
                previous = self._assign_ranks(
                    self._calculate_rankings_from_results(
                        self._results_before(results, latest_start_date), current_season, gender_filter
                    )
                )
                previous_ranks = {ranking[0]: ranking[-1] for ranking in previous}
                all_rankings.extend(ranking + (previous_ranks.get(ranking[0]),) for ranking in current)

            with sqlite3.connect(self.db_file) as conn:
                c = conn.cursor()
                c.executemany('''
                    INSERT INTO player_rankings
                    (player_id, name, fide_id, rating, tournaments_played, best_1, tournament_1, best_2, best_3, best_4, season, gender, rank, previous_rank)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', all_rankings)
                conn.commit()
                logger.info(f"Recalculated and stored rankings for {c.rowcount} players in season {current_season}.")

    def _calculate_rankings_from_results(self, all_results: Dict[int, List], season: int, gender_filter: Optional[str]) -> List[tuple]:
        """Calculate rankings from results, optionally filtering by gender."""
        player_rankings_insert_data = []

        for player_id, results in all_results.items():
            # Filter for KEN federation and valid results
            valid_results = [
                r
                for r in results
                if r["player"]["federation"] == "KEN"
                and (r.get("result_status", "valid") == "valid" or r.get("result_status") is None)
                and is_gp_eligible_player(r["player"].get("fide_id"), r["player"].get("name"))
            ]

            if not valid_results:
                continue

            player_info = valid_results[0]["player"]
            player_gender = player_info.get("gender")

            # For ladies rankings, only include female players
            if gender_filter == 'F':
                # Include if player is female OR result is from ladies section
                valid_results = [r for r in valid_results if
                                 player_gender == 'F' or r["tournament"].get("section") == "ladies"]
                if not valid_results:
                    continue

            valid_results.sort(key=lambda x: x["tpr"] if x["tpr"] else 0, reverse=True)

            best_1 = valid_results[0]["tpr"] if len(valid_results) >= 1 else 0
            tournament_1 = valid_results[0]["tournament"]["name"] if len(valid_results) >= 1 else None
            best_2 = sum(r["tpr"] for r in valid_results[:2]) / 2 if len(valid_results) >= 2 else 0
            best_3 = sum(r["tpr"] for r in valid_results[:3]) / 3 if len(valid_results) >= 3 else 0
            best_4 = sum(r["tpr"] for r in valid_results[:4]) / 4 if len(valid_results) >= 4 else 0

            # For storage: NULL gender = open rankings, 'F' = ladies rankings
            stored_gender = 'F' if gender_filter == 'F' else None

            player_rankings_insert_data.append(
                (
                    player_id,
                    player_info["name"],
                    player_info["fide_id"],
                    player_info["rating"],
                    len(valid_results),
                    round_half_up(best_1),
                    tournament_1,
                    round(best_2, 2),
                    round(best_3, 2),
                    round(best_4, 2),
                    season,
                    stored_gender,
                )
            )

        return player_rankings_insert_data


    def get_tournament_dates(self, tournament_id: str) -> Tuple[Optional[str], Optional[str]]:
        """Get start and end dates for a tournament."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute('SELECT start_date, end_date FROM tournaments WHERE id = ?', (tournament_id,))
            result = c.fetchone()
            if result:
                return result[0], result[1]
            return None, None
    
    def get_tournament_info(self, tournament_id: str) -> Optional[Dict]:
        """Get tournament info including short_name."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute(
                'SELECT name, short_name, start_date, end_date, location, rounds FROM tournaments WHERE id = ?',
                (tournament_id,),
            )
            result = c.fetchone()
            if result:
                return {
                    'name': result['name'],
                    'short_name': result['short_name'],
                    'start_date': result['start_date'],
                    'end_date': result['end_date'],
                    'location': result['location'],
                    'rounds': result['rounds'],
                }
            return None
            
    def find_sibling_tournament(self, tournament_id: str, short_name: str, section: str, season: str) -> Optional[str]:
        """Find sibling tournament (open <-> ladies) by short_name and season."""
        sibling_section = 'ladies' if section == 'open' else 'open'
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute(
                '''SELECT id FROM tournaments
                   WHERE short_name = ? AND section = ? AND start_date LIKE ? AND id != ?
                   LIMIT 1''',
                (short_name, sibling_section, f"{season}%", tournament_id),
            )
            row = c.fetchone()
            return row[0] if row else None

    def delete_tournament_data(self, tournament_id: str):
        """Delete tournament and its associated results."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute('DELETE FROM results WHERE tournament_id = ?', (tournament_id,))
            c.execute('DELETE FROM tournaments WHERE id = ?', (tournament_id,))
            conn.commit()
            logger.info(f"Deleted data for tournament ID: {tournament_id}")

    def does_tournament_exist(self, tournament_id: str) -> bool:
        """Check if a tournament ID exists in the tournaments table."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute("SELECT 1 FROM tournaments WHERE id = ? LIMIT 1", (tournament_id,))
            return c.fetchone() is not None

    def get_tournament_results_count(self, tournament_id: str) -> int:
        """Get the count of results for a specific tournament."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            # Ensure the results table exists, handle potential error if it doesn't
            # (Though usually it should exist if tournaments do)
            try:
                c.execute(
                    """
                    SELECT p.fide_id, p.name
                    FROM results r
                    JOIN players p ON r.player_id = p.id
                    WHERE r.tournament_id = ?
                    AND (r.result_status IS NULL OR r.result_status = 'valid')
                    """,
                    (tournament_id,),
                )
                return sum(1 for row in c.fetchall() if is_gp_eligible_player(row["fide_id"], row["name"]))
            except sqlite3.OperationalError as e:
                logger.error(f"Error counting results for tournament {tournament_id}: {e}")
                return 0 # Return 0 if table/column missing or other SQL error

    def get_all_tournament_results_counts(self, season: int = None) -> Dict[str, int]:
        """Get results counts for all tournaments in a single query."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            if season:
                c.execute('''
                    SELECT r.tournament_id, p.fide_id, p.name
                    FROM results r
                    JOIN tournaments t ON r.tournament_id = t.id
                    JOIN players p ON r.player_id = p.id
                    WHERE t.start_date LIKE ?
                    AND (r.result_status IS NULL OR r.result_status = 'valid')
                ''', (f'{season}%',))
            else:
                c.execute('''
                    SELECT r.tournament_id, p.fide_id, p.name
                    FROM results r
                    JOIN players p ON r.player_id = p.id
                    WHERE r.result_status IS NULL OR r.result_status = 'valid'
                ''')
            counts: Dict[str, int] = {}
            for tournament_id, fide_id, name in c.fetchall():
                if is_gp_eligible_player(fide_id, name):
                    counts[tournament_id] = counts.get(tournament_id, 0) + 1
            return counts

    def get_tournament_stats(self, tournament_id: str) -> Dict:
        """Get tournament stats: avgTop10TPR and avgTop24Rating."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            # Get top 10 TPRs (excluding invalid results)
            c.execute('''
                SELECT r.tpr, p.fide_id, p.name
                FROM results r
                JOIN players p ON r.player_id = p.id
                WHERE r.tournament_id = ? AND r.tpr IS NOT NULL
                AND (r.result_status IS NULL OR r.result_status = 'valid')
                ORDER BY r.tpr DESC
            ''', (tournament_id,))
            top10_tprs = [
                row["tpr"]
                for row in c.fetchall()
                if is_gp_eligible_player(row["fide_id"], row["name"])
            ][:10]
            avg_top10_tpr = round(sum(top10_tprs) / len(top10_tprs)) if top10_tprs else 0

            # Get top 24 ratings
            c.execute('''
                SELECT r.rating, p.fide_id, p.name
                FROM results r
                JOIN players p ON r.player_id = p.id
                WHERE r.tournament_id = ? AND r.rating IS NOT NULL
                ORDER BY r.rating DESC
            ''', (tournament_id,))
            top24_ratings = [
                row["rating"]
                for row in c.fetchall()
                if is_gp_eligible_player(row["fide_id"], row["name"])
            ][:24]
            avg_top24_rating = round(sum(top24_ratings) / len(top24_ratings)) if top24_ratings else 0

            return {
                'avg_top10_tpr': avg_top10_tpr,
                'avg_top24_rating': avg_top24_rating
            }

    def get_all_tournament_stats(self, season: int = None) -> Dict[str, Dict]:
        """Get tournament stats, excluding players who are not GP-eligible."""
        with sqlite3.connect(self.db_file) as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            # Get all tournament IDs
            if season:
                c.execute('SELECT id FROM tournaments WHERE start_date LIKE ?', (f'{season}%',))
            else:
                c.execute('SELECT id FROM tournaments')
            stats = {
                row["id"]: {
                    'avg_top10_tpr': 0,
                    'avg_top24_rating': 0,
                }
                for row in c.fetchall()
            }

            result_query = '''
                SELECT r.tournament_id, r.tpr, r.rating, r.result_status, p.fide_id, p.name
                FROM results r
                JOIN tournaments t ON r.tournament_id = t.id
                JOIN players p ON r.player_id = p.id
            '''
            params = []
            if season:
                result_query += ' WHERE t.start_date LIKE ?'
                params.append(f'{season}%')
            c.execute(result_query, params)

            tprs_by_tournament: Dict[str, List[int]] = {}
            ratings_by_tournament: Dict[str, List[int]] = {}
            for row in c.fetchall():
                if not is_gp_eligible_player(row["fide_id"], row["name"]):
                    continue

                tournament_id = row["tournament_id"]
                if row["tpr"] is not None and (row["result_status"] is None or row["result_status"] == "valid"):
                    tprs_by_tournament.setdefault(tournament_id, []).append(row["tpr"])
                if row["rating"] is not None:
                    ratings_by_tournament.setdefault(tournament_id, []).append(row["rating"])

            for tournament_id in stats:
                top10_tprs = sorted(tprs_by_tournament.get(tournament_id, []), reverse=True)[:10]
                top24_ratings = sorted(ratings_by_tournament.get(tournament_id, []), reverse=True)[:24]
                stats[tournament_id] = {
                    'avg_top10_tpr': round(sum(top10_tprs) / len(top10_tprs)) if top10_tprs else 0,
                    'avg_top24_rating': round(sum(top24_ratings) / len(top24_ratings)) if top24_ratings else 0,
                }

            return stats

    def update_tournament_dates(self, tournament_id: str, start_date: str, end_date: str):
        """Update tournament start and end dates."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute('''
                UPDATE tournaments 
                SET start_date = ?, end_date = ? 
                WHERE id = ?
            ''', (start_date, end_date, tournament_id))
            conn.commit()
            return c.rowcount

    def update_tournament_metadata(self, tournament_id: str, **kwargs):
        """Update tournament metadata fields."""
        allowed = {'name', 'short_name', 'start_date', 'end_date', 'location', 'rounds', 'section', 'source_id'}
        updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
        if not updates:
            return 0
        set_clause = ', '.join(f'{k} = ?' for k in updates)
        values = list(updates.values()) + [tournament_id]
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute(f'UPDATE tournaments SET {set_clause} WHERE id = ?', values)
            conn.commit()
            return c.rowcount

    def update_result(self, tournament_id: str, fide_id: str, **kwargs):
        """Update a result row identified by tournament_id and player fide_id."""
        allowed = {'rating', 'points', 'tpr', 'has_walkover', 'result_status'}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return 0
        set_clause = ', '.join(f'{k} = ?' for k in updates)
        values = list(updates.values()) + [tournament_id, fide_id]
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute(
                f'''UPDATE results SET {set_clause}
                    WHERE tournament_id = ? AND player_id = (SELECT id FROM players WHERE fide_id = ?)''',
                values,
            )
            conn.commit()
            return c.rowcount

    def delete_result(self, tournament_id: str, fide_id: str):
        """Delete a result row identified by tournament_id and player fide_id."""
        with sqlite3.connect(self.db_file) as conn:
            c = conn.cursor()
            c.execute(
                '''DELETE FROM results
                   WHERE tournament_id = ? AND player_id = (SELECT id FROM players WHERE fide_id = ?)''',
                (tournament_id, fide_id),
            )
            conn.commit()
            return c.rowcount
