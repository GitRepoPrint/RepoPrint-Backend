# Cálculo de Risco Contextual no Motor STRIDE

> O motor Python descrito aqui já não existe no backend (PR-B2). O mesmo cálculo corre agora no frontend, em
> `src/stride/engine/engine.ts` (`RISK_MATRIX`, `exposureOf`, `contextualRisk`), com o catálogo em
> `src/stride/engine/catalog.json`. Os caminhos abaixo são os de quando a mudança foi feita.

## 1. Problema Identificado
Anteriormente, o motor STRIDE (`app/engines/stride/defensive_stride_engine.py`) atribuía o campo `severity` copiando diretamente o valor estático definido em `app/engines/stride/stride_catalog.json`. Isto significava que um componente interno isolado recebia exatamente o mesmo nível de risco (`Critical`, `High`, `Medium`, `Low`) que um endpoint exposto diretamente à Internet, sem uma justificação contextual objetiva.

## 2. Solução Implementada (OWASP Risk Rating)
Passou a ser aplicado um modelo determinístico baseado na metodologia **OWASP Risk Rating** (*Impacto Base × Exposição no DFD*), mantendo 100% de compatibilidade com os schemas e endpoints existentes:

1. **Impacto Base (`base_severity`)**:
   - Proveniente da regra em `stride_catalog.json` e fundamentado pelas respetivas referências **MITRE CWE**, **OWASP Top 10 / API Top 10** e **OWASP pytm**.
2. **Exposição / Probabilidade (`exposure_level`)**:
   - Calculada dinamicamente a partir da topologia do DFD em `StrideEngine._assess_exposure`:
     - **High**: `external_entity`, fluxos que cruzam *trust boundaries* (`crosses_trust_boundary=True`), componentes ligados diretamente a uma `external_entity`, ou componentes com indicadores de entrada pública/HTTP (`is_public`, `exposes_api`, `handles_http`, `routes`).
     - **Medium**: fluxos de rede internos sem cruzamento de fronteira externa, ou componentes isolados sem topologia de fluxos (exposição neutra).
     - **Low**: componentes ou fluxos puramente internos num grafo conectado, sem ligação a `external_entity` nem exposição pública.
3. **Matriz `Impacto × Exposição` (`_RISK_MATRIX`)**:
   - `Medium` mantém a severidade base inalterada.
   - `High` eleva severidades mais baixas (`Low -> Medium`, `Medium -> High`, mantendo `High -> High` e `Critical -> Critical`).
   - `Low` reduz um nível (`Critical -> High`, `High -> Medium`, `Medium -> Low`, `Low -> Low`).
4. **Justificação Explícita (`risk_rationale`)**:
   - Cada finding inclui `base_severity`, `exposure_level` e `risk_rationale` no formato:
     `Base: <base_severity> (<referências>) | Exposure: <exposure_level> (<motivo>) -> <severity>`

## 3. Ficheiros Alterados
- `app/schemas/stride.py`: adicionado `ExposureLevel` e os campos retrocompatíveis `base_severity`, `exposure_level` e `risk_rationale` em `StrideFinding`.
- `app/engines/stride/defensive_stride_engine.py`: implementados `_RISK_MATRIX`, `_assess_exposure`, `_calculate_contextual_risk` e atualizado `_create_finding`.
- `tests/test_defensive_stride_engine.py` e `tests/test_stride_router.py`: adicionados testes unitários e de endpoint para elevação, redução, baseline, consistência de `summary_by_severity` e formatação de `risk_rationale`.

## 4. Fluxo de Trabalho e Avaliação
- **Equipa de Construção (3 subagentes *Hydrogen Low*)**: divididos por responsabilidade (`stride-schema-builder`, `stride-engine-builder`, `stride-test-builder`).
- **Equipa de Avaliação (2 subagentes *Hydrogen Medium*)**:
  - *Security & Code Evaluator*: aprovou a arquitetura e a retrocompatibilidade e identificou que `_assess_exposure` devia reutilizar `self._extract_properties()` para também ler atributos dentro de `extra` (corrigido de imediato).
  - *QA & Test Evaluator*: aprovou a qualidade e não-tautologia dos novos testes, confirmando ausência de regressões.
