import Box from '@mui/material/Box';
import Card from '@mui/material/Card';
import IconButton from '@mui/material/IconButton';
import Table from '@mui/material/Table';
import TableBody from '@mui/material/TableBody';
import TableCell from '@mui/material/TableCell';
import TableContainer from '@mui/material/TableContainer';
import TableHead from '@mui/material/TableHead';
import TableRow from '@mui/material/TableRow';
import Tooltip from '@mui/material/Tooltip';
import Typography from '@mui/material/Typography';
import { useTheme } from '@mui/material/styles';
import CheckCircleOutline from '@mui/icons-material/CheckCircleOutline';
import InfoOutlined from '@mui/icons-material/InfoOutlined';
import RemoveCircleOutline from '@mui/icons-material/RemoveCircleOutline';
import TrendingFlat from '@mui/icons-material/TrendingFlat';
import { compareMetric, formatMetricChange, formatMetricValue, metricInfo, Verdict } from '../../Domain/metrics';

export interface MetricComparison {
    /** Stable identifier such as "sharpe": every rule about the metric is looked up by it. */
    metricKey: string;
    /** The name to show, in Ukrainian. */
    metricName: string;
    /** The API's own statement of which way is better; the rules in Domain/metrics.ts agree with it. */
    lowerIsBetter?: boolean;
    strategyBaseValue: number;
    strategyOptimizedValue: number;
    /** Equal weights (1/N) over the same window; missing from an older API. */
    strategyEqualWeightValue?: number | null;
}

const LABELS: Record<Verdict, string> = { better: 'краще', worse: 'гірше', same: 'без змін' };

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
    const { app } = useTheme();
    const color = { better: app.gain, worse: app.loss, same: app.flat }[verdict];
    const Icon = { better: CheckCircleOutline, worse: RemoveCircleOutline, same: TrendingFlat }[verdict];
    return (
        <Box component="span" sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.5, color, fontSize: '0.8125rem', fontWeight: 600 }}>
            <Icon aria-hidden sx={{ fontSize: 16 }} />
            {LABELS[verdict]}
        </Box>
    );
}

/** How many metrics improved: shown above the table as the one-line answer. */
export function countVerdicts(comparisons: MetricComparison[]) {
    const verdicts = comparisons.map((item) => compareMetric(item.metricKey, item.strategyBaseValue, item.strategyOptimizedValue));
    return { better: verdicts.filter((v) => v === 'better').length, total: verdicts.length };
}

/** The same count against equal weights, or null when the API did not send them. */
export function countVerdictsAgainstEqualWeights(comparisons: MetricComparison[]) {
    if (!hasEqualWeights(comparisons)) return null;
    const verdicts = comparisons.map((item) => compareMetric(item.metricKey, item.strategyEqualWeightValue as number, item.strategyOptimizedValue));
    return { better: verdicts.filter((v) => v === 'better').length, total: verdicts.length };
}

export function hasEqualWeights(comparisons: MetricComparison[]) {
    return comparisons.length > 0 && comparisons.every((item) => typeof item.strategyEqualWeightValue === 'number');
}

export default function MetricsTable({ comparisons }: { comparisons: MetricComparison[] }) {
    const equal = hasEqualWeights(comparisons);
    return (
        <Card component="section" aria-labelledby="metrics-title" sx={{ minWidth: 0 }}>
            <Box sx={{ px: 2.5, pt: 2.5, pb: 2 }}>
                <Typography id="metrics-title" variant="h2">Порівняння показників</Typography>
                <Typography variant="body2" color="text.secondary">
                    {equal
                        ? 'Поточні ваги, максимум Шарпа і рівні ваги за той самий історичний період. Зміна і висновок — максимум Шарпа проти поточних ваг.'
                        : 'Поточні ваги проти максимуму Шарпа за той самий історичний період'}
                </Typography>
            </Box>
            <TableContainer>
                <Table aria-label="Порівняння показників" sx={{ minWidth: equal ? 760 : 640 }}>
                    <TableHead>
                        <TableRow>
                            <TableCell sx={{ pl: 2.5 }}>Показник</TableCell>
                            <TableCell align="right">Поточний портфель</TableCell>
                            <TableCell align="right">Максимум Шарпа</TableCell>
                            <TableCell align="right">Зміна</TableCell>
                            <TableCell sx={equal ? undefined : { pr: 2.5 }}>Висновок</TableCell>
                            {equal && <TableCell align="right" sx={{ pr: 2.5 }}>Рівні ваги (1/N)</TableCell>}
                        </TableRow>
                    </TableHead>
                    <TableBody>
                        {comparisons.map((item) => {
                            const info = metricInfo(item.metricKey);
                            const verdict = compareMetric(item.metricKey, item.strategyBaseValue, item.strategyOptimizedValue);
                            return (
                                <TableRow key={item.metricKey}>
                                    <TableCell sx={{ pl: 2.5 }}>
                                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                            <span>{item.metricName}</span>
                                            {info.description && (
                                                <Tooltip title={info.description} enterTouchDelay={0}>
                                                    <IconButton size="small" aria-label={`Що означає «${item.metricName}»`} sx={{ color: 'text.disabled', p: 0.25 }}>
                                                        <InfoOutlined sx={{ fontSize: 16 }} />
                                                    </IconButton>
                                                </Tooltip>
                                            )}
                                        </Box>
                                    </TableCell>
                                    <TableCell align="right" sx={{ color: 'text.secondary' }}>
                                        {formatMetricValue(item.metricKey, item.strategyBaseValue)}
                                    </TableCell>
                                    <TableCell align="right" sx={{ fontWeight: 600 }}>
                                        {formatMetricValue(item.metricKey, item.strategyOptimizedValue)}
                                    </TableCell>
                                    <TableCell align="right" sx={{ color: 'text.secondary' }}>
                                        {formatMetricChange(item.metricKey, item.strategyBaseValue, item.strategyOptimizedValue)}
                                    </TableCell>
                                    <TableCell sx={equal ? undefined : { pr: 2.5 }}>
                                        <VerdictBadge verdict={verdict} />
                                    </TableCell>
                                    {equal && (
                                        <TableCell align="right" sx={{ pr: 2.5, color: 'text.secondary' }}>
                                            {formatMetricValue(item.metricKey, item.strategyEqualWeightValue as number)}
                                        </TableCell>
                                    )}
                                </TableRow>
                            );
                        })}
                    </TableBody>
                </Table>
            </TableContainer>
        </Card>
    );
}
