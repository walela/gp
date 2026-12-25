"""
Scraper for chess-results.com to collect tournament data and TPRs for Kenyan players.
"""
import re
import logging
from datetime import datetime
from urllib.parse import parse_qsl, urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from typing import List, Optional, Tuple, Dict, Any
from dataclasses import dataclass
from server.db import Database
from server.players.player_eligibility import is_gp_eligible_player
from server.tournaments.tournament_metadata import infer_location

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize database
db = Database()

@dataclass
class Player:
    name: str
    fide_id: Optional[str]
    federation: str
    rating: Optional[int]
    gender: Optional[str] = None
    title: Optional[str] = None
    club: Optional[str] = None

@dataclass
class TournamentResult:
    player: Player
    games_played: int
    total_rounds: int
    points: float
    tpr: Optional[float]
    has_walkover: bool
    rank: int
    start_rank: int
    # Chess-Results' FIDE rating change, which leaves out games against unrated opponents.
    rating_change: Optional[float] = None

class ChessResultsScraper:
    def __init__(self):
        self.session = requests.Session()
        # Add headers to mimic browser behavior
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        })
        self.base_urls = [
            "https://chess-results.com",
            "https://s1.chess-results.com",
            "https://s2.chess-results.com",
        ]

    def _request(self, method: str, path: str, *, params=None, data=None) -> requests.Response:
        """Attempt a request against the known chess-results mirrors."""
        last_exc: Optional[Exception] = None
        normalized_path = path.lstrip("/")

        for base in self.base_urls:
            url = f"{base}/{normalized_path}"
            try:
                response = self.session.request(method, url, params=params, data=data, timeout=20)
                response.raise_for_status()
                return response
            except requests.RequestException as exc:
                last_exc = exc
                logger.warning("Request to %s failed: %s", url, exc)

        raise requests.RequestException(f"All chess-results mirrors failed for {path}") from last_exc
    
    def get_available_sections(self, tournament_id: str) -> List[Dict[str, Any]]:
        """
        Get available sections for a tournament.
        Returns list of dicts with:
        - name: section name
        - tournament_id: target tournament id for this section
        - url_param: optional querystring needed for this section (e.g. wi=1)
        - is_ladies: whether section appears to be ladies/women

        Note: On chess-results, different sections are often separate tournaments
        with different IDs, linked via the "Tournament selection" row.
        """
        response = self._request("GET", f"tnr{tournament_id}.aspx", params={"lan": 1, "flag": 30})
        soup = BeautifulSoup(response.text, 'html.parser')

        # Archived tournaments hide cross-links until "Show tournament details" is submitted.
        if "tournament selection" not in soup.get_text(" ", strip=True).lower():
            details_submit = soup.find("input", attrs={"name": "cb_alleDetails"})
            form = details_submit.find_parent("form") if details_submit else None
            if details_submit and form:
                # POST back to the same mirror that served the GET
                action = form.get("action") or f"./tnr{tournament_id}.aspx?lan=1&flag=30"
                form_url = urljoin(response.url, action)

                payload = {}
                for input_tag in form.find_all("input"):
                    name = input_tag.get("name")
                    if not name:
                        continue
                    input_type = (input_tag.get("type") or "").lower()
                    if input_type in {"hidden", "text"}:
                        payload[name] = input_tag.get("value", "")

                payload["cb_alleDetails"] = details_submit.get("value", "Show tournament details")
                details_response = self.session.post(form_url, data=payload, timeout=20)
                details_response.raise_for_status()
                soup = BeautifulSoup(details_response.text, "html.parser")

        sections = []

        # Find the "Tournament selection" row in the table
        for row in soup.find_all('tr'):
            cells = row.find_all('td')
            if len(cells) >= 2:
                first_cell_text = cells[0].get_text(strip=True).lower()
                if 'tournament selection' in first_cell_text:
                    # Found the row, parse the second cell
                    second_cell = cells[1]

                    # Check for bold/italic text (current section)
                    current_section = second_cell.find(['b', 'i'])
                    if current_section:
                        section_name = current_section.get_text(strip=True)
                        sections.append({
                            'name': section_name,
                            'tournament_id': tournament_id,
                            'url_param': '',
                            'is_ladies': 'ladies' in section_name.lower() or 'women' in section_name.lower()
                        })

                    # Get links to other sections (different tournament IDs)
                    # Only include links that point to a DIFFERENT tournament ID
                    # (nav links like "Statistics", "Alphabetical list" point to the same ID)
                    links = second_cell.find_all('a')
                    for link in links:
                        section_name = link.get_text(strip=True)
                        href = link.get('href', '')

                        # Extract tournament ID from href like "tnr1339860.aspx?..."
                        import re
                        match = re.search(r'tnr(\d+)\.aspx', href)
                        if match:
                            section_tournament_id = match.group(1)
                            # Skip links that point to the same tournament (nav links, not sections)
                            if section_tournament_id == tournament_id:
                                continue
                            parsed_href = urlparse(href)
                            # Keep section-specific params; drop generic display params.
                            filtered_params = [
                                (k, v)
                                for k, v in parse_qsl(parsed_href.query, keep_blank_values=True)
                                if k not in {"lan", "flag", "art", "SNode"}
                            ]
                            section_param = "&".join(f"{k}={v}" for k, v in filtered_params)
                            sections.append({
                                'name': section_name,
                                'tournament_id': section_tournament_id,
                                'url_param': section_param,
                                'is_ladies': 'ladies' in section_name.lower() or 'women' in section_name.lower()
                            })
                    break

        # If no sections found, assume it's a single-section tournament (Open)
        if not sections:
            sections.append({'name': 'Open Section', 'tournament_id': tournament_id, 'url_param': '', 'is_ladies': False})

        return sections

    def get_tournament_data(self, tournament_id: str, section_param: str = '', round_number: int = None) -> Tuple[str, List[TournamentResult], Dict[str, Optional[Any]]]:
        """
        Get tournament data for a given tournament ID and optional section.
        section_param: URL parameter for specific section (e.g., 'wi=1' for ladies)
        round_number: specific round to fetch standings for (None = latest/final)
        """
        # Build params
        params = {"lan": 1}
        if section_param:
            # Parse section_param like 'wi=1' into dict
            for param in section_param.split('&'):
                if '=' in param:
                    key, value = param.split('=', 1)
                    params[key] = value

        # Fetch tournament info
        response = self._request("GET", f"tnr{tournament_id}.aspx", params=params)
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # Get tournament name and round count
        title_text = soup.find('title').text
        title_parts = title_text.split('-')
        # Discard the first 3 standard parts ("Chess", "Results Server Chess", "results.com")
        if len(title_parts) > 3:
            tournament_name = ' '.join(part.strip() for part in title_parts[3:]).strip()
        else:
            # Fallback if title format is unexpected
            tournament_name = title_parts[-1].strip()
            
        # Detect ladies/women anywhere in the title (case-insensitive whole-word match).
        # Detection is decoupled from name-cleaning so we don't accidentally rename
        # existing tournaments whose stored names include a bare "Ladies"/"Open" suffix.
        is_ladies_section = bool(re.search(r'\b(ladies|women)\b', tournament_name, re.IGNORECASE))

        # Strip only the explicit "{X} Section" suffixes for cleaner names.
        for suffix in ["Open Section", "Ladies Section", "Women Section"]:
            if tournament_name.lower().endswith(suffix.lower()):
                tournament_name = tournament_name[:-len(suffix)].strip()
                break

        # Section param (e.g. wi=1) is an unambiguous ladies signal
        if 'wi=' in section_param:
            is_ladies_section = True

        round_count, start_date, end_date = self._get_round_count_and_dates(tournament_id, section_param)
        if tournament_id == "1126042":
            round_count = 8

        # Use specified round or default to total round count
        fetch_round = round_number if round_number else round_count

        # Fetch the ranking page for the specified round with complete list
        ranking_params = {"lan": 1, "art": 1, "rd": fetch_round, "zeilen": 99999}
        # Add section params
        if section_param:
            for param in section_param.split('&'):
                if '=' in param:
                    key, value = param.split('=', 1)
                    ranking_params[key] = value

        response = self._request(
            "GET",
            f"tnr{tournament_id}.aspx",
            params=ranking_params,
        )
        soup = BeautifulSoup(response.text, 'html.parser')

        # Parse standings table
        results = self._parse_standings(soup, fetch_round, tournament_id)

        metadata = {
            "rounds": round_count,
            "round_fetched": fetch_round,
            "location": infer_location(tournament_name),
            "start_date": start_date,
            "end_date": end_date,
            "section": "ladies" if is_ladies_section else "open",
        }

        return tournament_name, results, metadata

    def _get_round_count_and_dates(self, tournament_id: str, section_param: str = '') -> Tuple[int, Optional[str], Optional[str]]:
        """Extract total number of rounds and tournament dates from the details page."""
        details_path = f"tnr{tournament_id}.aspx"
        round_count = None
        details_soup = None
        start_date_iso: Optional[str] = None
        end_date_iso: Optional[str] = None
        
        try:
            # Initial GET request
            logger.info(f"Fetching initial details page for tournament {tournament_id}")
            details_params = {"lan": 1, "flag": 30, "turdet": "YES"}
            # Add section params
            if section_param:
                for param in section_param.split('&'):
                    if '=' in param:
                        key, value = param.split('=', 1)
                        details_params[key] = value
            get_response = self._request(
                "GET",
                details_path,
                params=details_params,
            )
            get_response.raise_for_status()
            initial_soup = BeautifulSoup(get_response.text, 'html.parser')

            # Check if the 'Show details' button exists
            details_button = initial_soup.find('input', {'name': 'cb_alleDetails'})

            if details_button:
                logger.info("Details button found, simulating POST click...")
                form = details_button.find_parent("form")
                action = (form.get("action") if form else None) or f"./{details_path}?lan=1&flag=30"
                # POST back to the same mirror that served the GET
                form_url = urljoin(get_response.url, action)

                form_data = {}
                for input_tag in initial_soup.find_all('input'):
                    name = input_tag.get('name')
                    if not name:
                        continue
                    input_type = (input_tag.get('type') or '').lower()
                    if input_type in {'hidden', 'text'}:
                        form_data[name] = input_tag.get('value', '')

                form_data['cb_alleDetails'] = details_button.get('value', 'Show tournament details')

                # POST directly to the same mirror (not via _request which cycles mirrors)
                post_response = self.session.post(form_url, data=form_data, timeout=20)
                post_response.raise_for_status()
                details_soup = BeautifulSoup(post_response.text, 'html.parser')
            else:
                # No button found, details should be directly available
                logger.info("Details button not found, using initial page content.")
                details_soup = initial_soup

            # --- Parse the final soup (either from GET or POST) ---
            if details_soup is None:
                 raise ValueError("Failed to obtain details page content after GET/POST.")
                 
            # Find all tables that might contain the details
            detail_tables = details_soup.find_all('table') 
            found = False
            for table in detail_tables:
                rows = table.find_all('tr')
                for row in rows:
                    cells = row.find_all('td') # Find all td cells, regardless of class
                    if len(cells) >= 2 and cells[0].text.strip().lower() == 'number of rounds': # Case-insensitive compare
                        round_count = int(cells[1].text.strip())
                        logger.info(f"Found round count ({round_count}) for tournament {tournament_id}")
                        found = True
                        break # Exit inner loop once found
                if found:
                    break # Exit outer loop once found

            if details_soup:
                start_date_iso, end_date_iso = self._extract_dates(details_soup)
                 
        except requests.exceptions.RequestException as e:
            logger.error(f"HTTP Error accessing details page for tournament {tournament_id}: {e}")
        except (AttributeError, ValueError, TypeError, IndexError) as e:
            logger.error(f"Failed to parse round count from details page for tournament {tournament_id}: {e}")

        if round_count is None:
            logger.error(
                "⚠️  Round count missing for tournament %s — defaulting to 9. "
                "Verify and override before trusting standings.",
                tournament_id,
            )
            round_count = 9
            
        return round_count, start_date_iso, end_date_iso

    def _extract_dates(self, details_soup: BeautifulSoup) -> Tuple[Optional[str], Optional[str]]:
        """Extract start and end dates from the details soup.

        Anchors on the row whose label cell is 'Date' (or 'Datum'). The value cell
        contains formats like '2026/05/09 to 2026/05/10' or '09.05.2026 - 10.05.2026'.
        Falls back to greedy page-wide regex if the labelled row isn't found.
        """
        value_text: Optional[str] = None
        for row in details_soup.find_all('tr'):
            cells = row.find_all('td')
            if len(cells) < 2:
                continue
            label = cells[0].get_text(strip=True).rstrip(':').lower()
            if label in {'date', 'datum'}:
                value_text = cells[1].get_text(' ', strip=True)
                break

        if value_text:
            dates = self._parse_date_pair(value_text)
            if dates[0]:
                return dates

        # Fallback: greedy scan of the whole page (legacy behaviour).
        logger.warning("Date row not found on details page; falling back to page-wide regex.")
        return self._parse_date_pair(details_soup.get_text(' ', strip=True))

    @staticmethod
    def _parse_date_pair(text: str) -> Tuple[Optional[str], Optional[str]]:
        """Find up to two dates in `text`. Supports yyyy/mm/dd, yyyy-mm-dd, dd.mm.yyyy.

        Returns (start, end) as ISO strings, swapping if start > end.
        """
        patterns = [
            (re.compile(r'\b(\d{4})[/-](\d{1,2})[/-](\d{1,2})\b'), '%Y-%m-%d'),
            (re.compile(r'\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b'),     '%d.%m.%Y'),
        ]
        found: List[str] = []
        for regex, fmt in patterns:
            for match in regex.findall(text):
                raw = '-'.join(match) if fmt == '%Y-%m-%d' else '.'.join(match)
                try:
                    iso = datetime.strptime(raw, fmt).date().isoformat()
                except ValueError:
                    continue
                if iso not in found:
                    found.append(iso)
            if found:
                break  # prefer first format that matched

        if not found:
            return None, None
        if len(found) == 1:
            return found[0], found[0]
        start, end = found[0], found[1]
        if start > end:
            start, end = end, start
        return start, end
    
    def _parse_standings(self, soup: BeautifulSoup, total_rounds: int, tournament_id: str = None) -> List[TournamentResult]:
        """Parse the standings table and return list of tournament results."""
        results = []
        
        # Find the standings table
        table = soup.find('table', {'class': 'CRs1'})
        if not table:
            return results
            
        # Get headers to find column indices
        headers = self._get_table_headers(table)
        if not headers:
            return results
            
        # Process each row
        rows = table.find_all('tr')[1:]  # Skip header row
        for row in rows:
            cells = row.find_all('td')
            if len(cells) < len(headers):
                continue
            
            # Use standard parsing logic for all tournaments (art=1 view)
            if 'KEN' not in cells[headers.index('fed')].text:
                continue
                
            # Get player info
            name = cells[headers.index('name')].text.strip()
            # Handle both 'rtg' and 'rtgi' headers
            rating_header = 'rtg' if 'rtg' in headers else 'rtgi'
            rating = int(cells[headers.index(rating_header)].text) if cells[headers.index(rating_header)].text.strip() else 0
            points = float(cells[headers.index('pts.')].text.replace(',', '.'))
            rank = int(cells[headers.index('rk.')].text)
            start_rank = int(cells[headers.index('sno')].text)
            
            # Calculate TPR from an explicitly labelled standings column when
            # available. Event-specific TB columns are not safe fallbacks: their
            # meaning is configured by the organiser and may be Buchholz, wins,
            # rating K-factor, etc.
            tpr = 0
            tpr_columns = ['rp', 'tpr', 'perf']
            for col in tpr_columns:
                if col in headers:
                    tpr_cell = cells[headers.index(col)]
                    if tpr_cell.text.strip() and tpr_cell.text.strip() != '-':
                        try:
                            tpr = int(tpr_cell.text.strip())
                        except ValueError:
                            tpr = 0
                    break

            player_details = self._get_player_details(tournament_id, start_rank)
            fide_id = player_details["fide_id"]
            if player_details["tpr"] is not None:
                tpr = player_details["tpr"]

            gender = None
            if 'sex' in headers:
                sex = cells[headers.index('sex')].get_text(strip=True).lower()
                if sex in {'f', 'w'}:
                    gender = 'F'
        
            # Create player and result objects
            player = Player(
                name=name,
                fide_id=fide_id,
                federation="KEN",
                rating=rating,
                gender=gender,
            )
            result = TournamentResult(
                player=player,
                games_played=total_rounds,
                total_rounds=total_rounds,
                points=points,
                tpr=tpr,
                has_walkover=player_details["has_walkover"],
                rank=rank,
                start_rank=start_rank,
                rating_change=player_details["rating_change"],
            )
            
            results.append(result)
            
        return results
    
    def _get_table_headers(self, table):
        headers = []
        header_row = table.find('tr')
        for cell in header_row.find_all(['td', 'th']):
            header = cell.text.strip().lower()
            headers.append(header)
        return headers
    
    def _get_player_details(self, tournament_id: str, start_rank: int) -> Dict[str, Any]:
        """Return FIDE ID, performance rating, and walkover state from player details."""
        details = {"fide_id": None, "tpr": None, "has_walkover": False, "rating_change": None}
        try:
            response = self._request(
                "GET",
                f"tnr{tournament_id}.aspx",
                params={
                    "lan": 1,
                    "art": 9,
                    "fed": "KEN",
                    "turdet": "YES",
                    "flag": 30,
                    "snr": start_rank,
                },
            )
            player_soup = BeautifulSoup(response.text, 'html.parser')

            fide_row = player_soup.find('td', string=re.compile(r'Fide-ID'))
            if fide_row and fide_row.find_next_sibling('td'):
                fide_id = fide_row.find_next_sibling('td').text.strip()
                if fide_id and fide_id.isdigit():
                    details["fide_id"] = fide_id

            performance_row = player_soup.find(
                'td', string=re.compile(r'^\s*Performance rating\s*$', re.IGNORECASE)
            )
            if performance_row and performance_row.find_next_sibling('td'):
                performance_text = performance_row.find_next_sibling('td').get_text(strip=True)
                match = re.search(r'-?\d+', performance_text)
                if match:
                    details["tpr"] = int(match.group())

            change_row = player_soup.find('td', string=re.compile(r'^\s*FIDE rtg \+/-\s*$', re.IGNORECASE))
            if change_row and change_row.find_next_sibling('td'):
                match = re.search(r'-?\d+(?:[.,]\d+)?', change_row.find_next_sibling('td').get_text(strip=True))
                if match:
                    details["rating_change"] = float(match.group().replace(',', '.'))

            for table in player_soup.find_all('table', {'class': 'CRs1'}):
                if "Rd." in table.text:
                    results_text = table.get_text(" ", strip=True)
                    details["has_walkover"] = 'K' in results_text or 'not paired' in results_text
                    break
        except Exception as e:
            logger.error(f"Error extracting player details: {str(e)}")

        return details

    def _extract_fide_id(self, cell, tournament_id: str, start_rank: int) -> Optional[str]:
        """Extract FIDE ID from the player's details page."""
        return self._get_player_details(tournament_id, start_rank)["fide_id"]
    
    def _extract_rating(self, rating_text: str) -> Optional[int]:
        """Extract numerical rating from text."""
        try:
            # Remove any non-digit characters except minus sign
            clean_text = ''.join(c for c in rating_text if c.isdigit() or c == '-')
            return int(clean_text) if clean_text else None
        except ValueError:
            return None
            
    def _check_for_walkover(self, tournament_id: str, start_rank: int, name: str) -> bool:
        """
        Check if a player likely had a walkover based on their points.
        This is a simplified check - ideally we'd look at individual games.
        """
        return self._get_player_details(tournament_id, start_rank)["has_walkover"]
    
    def is_eligible_result(self, result: TournamentResult) -> bool:
        """
        Checks if a tournament result is eligible for GP points.
        
        Args:
            result: TournamentResult to validate
            
        Returns:
            True if the result is eligible (completed all rounds, no walkovers)
        """
        return (
            result.games_played == result.total_rounds
            and not result.has_walkover
            and result.player.federation == "KEN"
            and is_gp_eligible_player(result.player.fide_id, result.player.name)
        )


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Scrape chess tournament results.')
    parser.add_argument('tournament_ids', metavar='ID', type=str, nargs='+',
                        help='One or more tournament IDs to scrape')

    args = parser.parse_args()

    scraper = ChessResultsScraper()
    db = Database() # Ensure db is initialized

    for tournament_id in args.tournament_ids:
        logger.info(f"--- Processing tournament: {tournament_id} ---")
        try:
            tournament_name, results = scraper.get_tournament_data(tournament_id)
            if tournament_name and results:
                logger.info(f"Scraped {len(results)} results for {tournament_name} ({tournament_id}). Saving to database...")
                # Calculate TPR before saving (ensure _calculate_tpr is accessible or logic moved)
                # Note: TPR calculation was moved into db.save_tournament previously, check that logic.
                # Assuming db.save_tournament now handles TPR implicitly or it needs data
                db.save_tournament(tournament_id, tournament_name, results)
                logger.info(f"Successfully saved tournament {tournament_id}.")
            elif tournament_name:
                logger.warning(f"Scraped tournament {tournament_name} ({tournament_id}) but found no results.")
            else:
                logger.warning(f"Could not scrape data for tournament {tournament_id}. Name or results missing.")
        except Exception as e:
            logger.error(f"An error occurred while processing tournament {tournament_id}: {e}", exc_info=True)
        logger.info(f"--- Finished processing tournament: {tournament_id} ---")

    logger.info("Scraping complete.")
