import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { analyticsQuery, PERIODS, type Bucket, type Period } from '../api'
import { Chart } from '../components/Chart'
import { DataTable, type Column } from '../components/DataTable'
import { PageHeader } from '../components/PageHeader'
import { PageRows, useView } from '../components/Pager'
import { Select } from '../components/Select'
import { StatTile } from '../components/StatTile'
import { Loaded } from '../components/states'
import { Time } from '../components/Time'
import {
  axisStep,
  axisTimeStep,
  failureRate,
  formatClock,
  formatCount,
  formatDay,
  seconds,
} from '../format'

const LABELS: Record<Period, string> = {
  hour: 'Last hour',
  day: 'Last 24 hours',
  week: 'Last 7 days',
}

const FROM: Column<Bucket> = { label: 'From', cell: ({ start }) => <Time value={start} /> }

const RUN_COLUMNS: Column<Bucket>[] = [
  FROM,
  { label: 'Completed', cell: ({ completed }) => formatCount(completed), numeric: true },
  { label: 'Failed', cell: ({ failed }) => formatCount(failed), numeric: true },
  { label: 'Failure rate', cell: failureRate, numeric: true },
]

const TIME_COLUMNS: Column<Bucket>[] = [
  FROM,
  { label: 'Waiting, median', cell: (row) => seconds(row.waiting_median), numeric: true },
  { label: 'Waiting, 95%', cell: (row) => seconds(row.waiting_p95), numeric: true },
  { label: 'Running, median', cell: (row) => seconds(row.running_median), numeric: true },
  { label: 'Running, 95%', cell: (row) => seconds(row.running_p95), numeric: true },
]

export function Analytics() {
  const { params, show } = useView()
  const period = PERIODS.find((known) => known === params.get('period')) ?? 'day'
  const analytics = useQuery({ ...analyticsQuery(period), placeholderData: keepPreviousData })
  return (
    <>
      <PageHeader title="Analytics">
        Runs in every application. A job that needs three tries counts as three runs. Refreshed
        every 30 seconds.
      </PageHeader>
      <div className="mb-6 w-48">
        <Select
          label="Period"
          value={period}
          onChange={(event) => show({ period: event.target.value })}
        >
          {PERIODS.map((value) => (
            <option key={value} value={value}>
              {LABELS[value]}
            </option>
          ))}
        </Select>
      </div>
      <Loaded query={analytics}>
        {({ total, buckets }) => {
          const table = { rows: buckets, rowKey: ({ start }: Bucket) => start }
          const formatStart =
            buckets.length === 7 ? formatDay : formatClock // a week has one column per day
          return (
            <PageRows query={analytics}>
              <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4 lg:gap-6">
                <StatTile label="Runs" value={formatCount(total.completed + total.failed)}>
                  {formatCount(total.completed)} completed, {formatCount(total.failed)} failed
                </StatTile>
                <StatTile label="Failure rate" value={failureRate(total)}>
                  Without cancelled and released runs
                </StatTile>
                <StatTile label="Median waiting time" value={seconds(total.waiting_median)}>
                  95% within {seconds(total.waiting_p95)}
                </StatTile>
                <StatTile label="Median running time" value={seconds(total.running_median)}>
                  95% within {seconds(total.running_p95)}
                </StatTile>
              </dl>
              <div className="mt-8 grid gap-8 xl:grid-cols-2 xl:gap-12">
                <Chart
                  title="Runs"
                  buckets={buckets}
                  stacked
                  series={[
                    {
                      name: 'Completed',
                      colour: 'bg-success-dot',
                      values: buckets.map(({ completed }) => completed),
                    },
                    {
                      name: 'Failed',
                      colour: 'bg-failed-dot',
                      values: buckets.map(({ failed }) => failed),
                    },
                  ]}
                  format={formatCount}
                  formatStart={formatStart}
                  stepFor={(max) => Math.max(1, axisStep(max))}
                >
                  <DataTable label="Runs" columns={RUN_COLUMNS} {...table} />
                </Chart>
                <Chart
                  title="Waiting and running time, 95th percentile"
                  buckets={buckets}
                  series={[
                    {
                      name: 'Waiting',
                      colour: 'bg-warning-dot',
                      values: buckets.map(({ waiting_p95 }) => waiting_p95),
                    },
                    {
                      name: 'Running',
                      colour: 'bg-running-dot',
                      values: buckets.map(({ running_p95 }) => running_p95),
                    },
                  ]}
                  format={seconds}
                  formatStart={formatStart}
                  stepFor={axisTimeStep}
                >
                  <DataTable label="Waiting and running time" columns={TIME_COLUMNS} {...table} />
                </Chart>
              </div>
            </PageRows>
          )
        }}
      </Loaded>
    </>
  )
}
