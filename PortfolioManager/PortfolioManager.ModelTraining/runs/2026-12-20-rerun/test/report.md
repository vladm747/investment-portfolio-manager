# Результати walk-forward тесту

Тест з 2000-01-01; обрані налаштування: {"vol_objective": "log", "var_method": "target", "vix": true, "garch_blend": true}.

## Волатильність, акції

| method                     |     n |    mae |   rmse |   qlike |   mz_b |   mz_r2 |
|:---------------------------|------:|-------:|-------:|--------:|-------:|--------:|
| vol_lgbm_log_vix_cal_garch | 31781 | 0.0683 | 0.1123 |  0.2404 | 0.9632 |  0.5574 |
| vol_system                 | 31789 | 0.1202 | 0.1678 |  0.4878 | 0.6229 |  0.1353 |
| vol_252                    | 31789 | 0.0863 | 0.1423 |  0.3412 | 0.6746 |  0.3786 |
| vol_ewma                   | 31789 | 0.076  | 0.1274 |  0.3634 | 0.7056 |  0.5182 |
| vol_garch                  | 31789 | 0.0774 | 0.1235 |  0.273  | 0.8296 |  0.49   |

## VaR 95%, акції

| method                  |     n |    mae |    bias |   spearman |
|:------------------------|------:|-------:|--------:|-----------:|
| var_lgbm_target_vix_cal | 31781 | 0.0083 |  0.0024 |     0.6762 |
| var_lgbm_target_vix     | 31781 | 0.0071 | -0.001  |     0.6925 |
| var_system              | 31789 | 0.0133 |  0.0075 |     0.3867 |
| var_hist252             | 31789 | 0.0091 |  0.0017 |     0.6223 |

Частка пробоїв: модель 5.07%, історичний VaR 252 дні 5.79%, параметричний VaR системи 3.72%. Кризові роки (2001, 2002, 2008, 2009, 2020, 2022): модель 5.89%, історичний 7.07%. Тест Купієця p = 0.000, Крістофферсена p = 0.000.

## Максимальна просадка, акції

| method       |     n |    mae |   rmse |   spearman |
|:-------------|------:|-------:|-------:|-----------:|
| mdd_lgbm_vix | 31781 | 0.0524 | 0.0771 |     0.5058 |
| mdd_hist     | 31789 | 0.066  | 0.0946 |     0.3909 |
| mdd_system   | 31789 | 0.5166 | 0.5454 |     0.213  |

## Тести Дібольда–Маріано (поправка Ньюї–Веста)

                         test  dates  relative  dm_stat  p_value
            vol_vs_ewma_qlike    318   -0.3385  -2.6389   0.0083
          vol_vs_system_qlike    318   -0.5074  -4.0014   0.0001
             vol_vs_system_ae    318   -0.4322 -14.0183   0.0000
             vol_vs_252_qlike    318   -0.2955  -4.0067   0.0001
            var_vs_hist252_ae    318   -0.0860  -2.0563   0.0398
             var_vs_system_ae    318   -0.3788  -9.5026   0.0000
               mdd_vs_hist_ae    318   -0.2071  -9.3977   0.0000
           vol_vs_garch_qlike    318   -0.1198  -6.3834   0.0000
  portfolio_vol_vs_ewma_qlike    318   -0.4137  -1.7169   0.0860
portfolio_vol_vs_system_qlike    318   -0.4112  -2.2686   0.0233
portfolio_cov_vs_direct_qlike    318    0.1533   1.8194   0.0689

## Критерії успіху

- ✅ vol_beats_ewma_qlike: QLIKE lower than EWMA, Diebold-Mariano p < 0.05
- ✅ vol_not_worse_than_garch: not significantly worse than GARCH at 5%
- ✅ var_coverage: breaches 4-6% over the test; in crisis years no more often than historical VaR 252
- ✅ mdd_beats_hist: MAE lower than the drawdown of the last H days, Diebold-Mariano p < 0.05
- ✅ intervals_80: 80% intervals contain the actual value 75-85% of the time
- ✅ portfolio_method: the portfolio volatility method with the lower QLIKE goes into the system

Портфелі: QLIKE прямого способу 0.2969, через коваріацію 0.3437; у систему йде спосіб «direct».
