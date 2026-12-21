import Link from 'next/link'
import { QualifierBadge } from '@/components/rankings/qualifier-badge'
import { SortableHeader } from '@/components/rankings/sortable-header'
import {
  CustomTable, CustomTableHeader, CustomTableBody, CustomTableRow, CustomTableHead, CustomTableCell
} from '@/components/ui/custom-table'
import { getQualifierConfig } from '@/lib/qualifiers'
import type { JuniorStandingsDetails } from '@/services/api'

export function JuniorStandings({ tournament }: { tournament: JuniorStandingsDetails }) {
  const path = `/tournament/${tournament.id}`
  const season = Number(tournament.start_date.slice(0, 4))
  const champion = getQualifierConfig(season, tournament.section)?.juniorChampion

  return (
    <CustomTable>
      <CustomTableHeader>
        <CustomTableRow className="bg-gray-50 border-b">
          <CustomTableHead className="w-[36px] text-right">
            <SortableHeader column="rank" label="#" align="right" basePath={path} className="sm:hidden" />
            <SortableHeader column="rank" label="Rank" align="right" basePath={path} className="hidden sm:block" />
          </CustomTableHead>
          <CustomTableHead>
            <SortableHeader column="name" label="Name" basePath={path} />
          </CustomTableHead>
          <CustomTableHead className="w-[40px] text-center">
            <span className="sr-only sm:not-sr-only">Qualified</span>
          </CustomTableHead>
          <CustomTableHead className="hidden md:table-cell">
            <SortableHeader column="start_rank" label="Starting Rank" align="right" basePath={path} />
          </CustomTableHead>
          <CustomTableHead>
            <SortableHeader column="points" label="Points" align="right" basePath={path} />
          </CustomTableHead>
        </CustomTableRow>
      </CustomTableHeader>
      <CustomTableBody>
        {tournament.results.map(({ player, rank, start_rank, points }) => (
          <CustomTableRow key={start_rank} className="hover:bg-gray-50 transition-colors">
            <CustomTableCell isHeader className="text-right tabular-nums">{rank}</CustomTableCell>
            <CustomTableCell>
              <Link
                href={`/player/${player.profile_id}?season=${season}`}
                className="font-medium text-blue-600 hover:underline">
                {player.name}
              </Link>
            </CustomTableCell>
            <CustomTableCell className="text-center">
              {champion && player.fide_id === champion && <QualifierBadge title="Qualified as national junior champion" />}
            </CustomTableCell>
            <CustomTableCell className="hidden md:table-cell text-right tabular-nums">{start_rank}</CustomTableCell>
            <CustomTableCell className="text-right tabular-nums">{points.toFixed(1)}/{tournament.rounds}</CustomTableCell>
          </CustomTableRow>
        ))}
      </CustomTableBody>
    </CustomTable>
  )
}
