# Результати walk-forward тесту

Тест з 2000-01-01; обрані налаштування: {"vol_objective": "log", "var_method": "target", "vix": false, "garch_blend": true}.

## Волатильність, акції

| method                 |     n |    mae |   rmse |   qlike |   mz_b |   mz_r2 |
|:-----------------------|------:|-------:|-------:|--------:|-------:|--------:|
| vol_lgbm_log_cal_garch | 31781 | 0.0685 | 0.1126 |  0.2433 | 0.9627 |  0.5552 |
| vol_ridge_cal          | 31781 | 0.0963 | 0.4352 |  0.2999 | 0.1573 |  0.2043 |
| vol_system             | 31789 | 0.1202 | 0.1678 |  0.4878 | 0.6229 |  0.1353 |
| vol_252                | 31789 | 0.0863 | 0.1423 |  0.3412 | 0.6746 |  0.3786 |
| vol_ewma               | 31789 | 0.076  | 0.1274 |  0.3634 | 0.7056 |  0.5182 |
| vol_garch              | 31789 | 0.0774 | 0.1235 |  0.273  | 0.8296 |  0.49   |

## VaR 95%, акції

| method              |     n |    mae |    bias |   spearman |
|:--------------------|------:|-------:|--------:|-----------:|
| var_lgbm_target_cal | 31781 | 0.0084 |  0.0025 |     0.6675 |
| var_lgbm_target     | 31781 | 0.0072 | -0.0009 |     0.6854 |
| var_ridge           | 31781 | 0.0073 | -0.0008 |     0.6803 |
| var_system          | 31789 | 0.0133 |  0.0075 |     0.3867 |
| var_hist252         | 31789 | 0.0091 |  0.0017 |     0.6223 |

Частка пробоїв: модель 5.04%, історичний VaR 252 дні 5.79%, параметричний VaR системи 3.72%. Кризові роки (2001, 2002, 2008, 2009, 2020, 2022): модель 5.93%, історичний 7.07%. Тест Купієця p = 0.000, Крістофферсена p = 0.000.

## Максимальна просадка, акції

| method     |     n |    mae |   rmse |   spearman |
|:-----------|------:|-------:|-------:|-----------:|
| mdd_lgbm   | 31781 | 0.0529 | 0.078  |     0.499  |
| mdd_ridge  | 31781 | 0.0533 | 0.0788 |     0.4901 |
| mdd_hist   | 31789 | 0.066  | 0.0946 |     0.3909 |
| mdd_system | 31789 | 0.5166 | 0.5454 |     0.213  |

## Тести Дібольда–Маріано (поправка Ньюї–Веста)

                         test  dates  relative  dm_stat  p_value
            vol_vs_ewma_qlike    318   -0.3306  -2.6742   0.0075
          vol_vs_system_qlike    318   -0.5015  -3.9234   0.0001
             vol_vs_system_ae    318   -0.4298 -14.0316   0.0000
             vol_vs_252_qlike    318   -0.2871  -3.9956   0.0001
            var_vs_hist252_ae    318   -0.0702  -1.7045   0.0883
             var_vs_system_ae    318   -0.3680  -9.1143   0.0000
               mdd_vs_hist_ae    318   -0.1986  -9.2022   0.0000
           vol_vs_garch_qlike    318   -0.1093  -6.0133   0.0000
  portfolio_vol_vs_ewma_qlike    318   -0.4031  -1.7199   0.0854
portfolio_vol_vs_system_qlike    318   -0.4006  -2.1907   0.0285
portfolio_cov_vs_direct_qlike    318    0.1431   1.7481   0.0804

## Критерії успіху

- ✅ vol_beats_ewma_qlike: QLIKE lower than EWMA, Diebold-Mariano p < 0.05
- ✅ vol_not_worse_than_garch: not significantly worse than GARCH at 5%
- ✅ var_coverage: breaches 4-6% over the test; in crisis years no more often than historical VaR 252
- ✅ mdd_beats_hist: MAE lower than the drawdown of the last H days, Diebold-Mariano p < 0.05
- ✅ intervals_80: 80% intervals contain the actual value 75-85% of the time
- ✅ portfolio_method: the portfolio volatility method with the lower QLIKE goes into the system

Портфелі: QLIKE прямого способу 0.3023, через коваріацію 0.3469; у систему йде спосіб «direct».
