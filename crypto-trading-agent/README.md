# Agente spot SOL/USDC con Phantom

Simulador local con precios públicos, historial persistente y un adaptador opcional para Phantom Agent Wallets. Funciona en macOS y Linux. El arranque normal no abre Phantom, crea direcciones ni requiere saldo. La estrategia incluida sirve para comprobar el circuito de decisiones. Su rentabilidad no está evaluada.

## Primer arranque en simulación

Desde un terminal con Git y Python **3.11 o posterior**:

```sh
git clone https://github.com/ahmedmandub15-cmyk/nextjs-boilerplate.git
cd nextjs-boilerplate/crypto-trading-agent
umask 077
cp -n .env.example .env
python3 -m unittest discover -s tests
python3 -m src.execution_engine once
```

Si ya tienes el repositorio, entra directamente en `crypto-trading-agent`. Las pruebas usan datos sintéticos locales. El último comando consulta internet y escribe la decisión en `logs/paper.sqlite3`. Un HOLD es un resultado normal. Un BLOCK incluye el motivo y devuelve código 2 cuando falla el ciclo. Si tu RPC público limita peticiones, sustituye la URL por la de tu proveedor.

**Tres valores de .env que debes revisar**. Los ejemplos ya permiten probar con acceso a las fuentes.

| Variable | Valor inicial | Uso |
| --- | --- | --- |
| `RPC_URL` | https://api.mainnet-beta.solana.com | Lecturas del clúster donde existen los mints y los pools observados. Para uso sostenido, usa un RPC HTTPS dedicado de Solana mainnet. |
| `PAPER_CAPITAL_USDC` | 1000 | Saldo ficticio inicial. Se aplica una sola vez al crear el historial paper. |
| `MAX_TRADE_USDC` | 10 | Tope nominal por orden. El motor toma el menor entre este valor, el límite JSON y el porcentaje de patrimonio. |

Conserva `DRY_RUN=true` y `MANUAL_CONFIRMATION=true`. La dirección de Phantom puede quedar vacía en paper. Las fuentes públicas de mercado y noticias funcionan sin API key.

```sh
python3 -m src.execution_engine scan      # Snapshot para inspección o para el analista
python3 -m src.execution_engine run       # Ciclos hasta Ctrl+C o una pausa persistente
python3 -m src.execution_engine history   # Un objeto JSON por línea, también mientras corre
```

## Cómo decide y qué se contabiliza

| Componente | Responsabilidad |
| --- | --- |
| `market_scanner.py` | Comprueba el genesis hash de Solana, los dos mints exactos, el programa SPL y los decimales. Selecciona el pool WSOL/USDC con más liquidez USD declarada por DEX Screener. Usa el precio en USDC por SOL, el volumen 24 h y la variación de 1 h. Lee RSS de CoinDesk y de política monetaria de la Reserva Federal. |
| `risk_manager.py` | Aplica lista blanca, tamaño, slippage modelado, liquidez, volumen, caducidad, estado de la posición y pausas. Solo considera compras al contado y ventas de la posición registrada. |
| `wallet_connector.py` | Usa el cliente Python de MCP por stdio y la CLI oficial de Phantom. Verifica la identidad remota, consulta los saldos SOL/USDC por RPC, pide una cotización y simula sus bytes exactos. |
| `execution_engine.py` | Mantiene un diario SQLite transaccional por modo, excluye procesos simultáneos y aplica el filtro antes de cada orden. En real solicita aprobación, registra intención, envía y reconcilia mediante una transacción finalizada. |
| `prompts/agent_instructions.md` | Instrucción de sistema para Grok u otro analista externo. El modelo puede vetar entradas. El motor conserva el control de fondos. |

**Reglas iniciales**: 1 % del patrimonio y 10 USDC por orden, una posición, stop al −2 %, objetivo al +4 %, slippage máximo solicitado de 30 puntos básicos (0,30 %), liquidez mínima de 1 M USD y volumen diario mínimo de 500 000 USD. Tres pérdidas consecutivas o tres ciclos con error bloquean el motor. Un cambio de identidad lo pausa inmediatamente. Son parámetros de diseño del proyecto. La documentación del flujo de swaps de Phantom no especifica un límite configurable equivalente por orden.

La señal de ejemplo requiere un titular favorable en inglés, variación de 1 h positiva de hasta el 3 %, ausencia de titulares de riesgo y datos macro recientes. Una publicación monetaria reciente veta entradas durante 12 horas. Los titulares solo aproximan el sentimiento. El RSS recoge publicaciones pasadas. Para valorar un evento futuro, el analista debe consultar un calendario adicional. Un feed sin evidencia bloquea compras. Una venta protectora puede evaluarse sin noticias.

El simulador descuenta el slippage configurado y una comisión hipotética de 10 puntos básicos por lado. No reproduce MEV, colas, impacto real ni comisiones exactas. El motor revisa stops en cada ciclo activo; no son órdenes residentes en cadena. Una caída del proceso, una pausa, la falta de liquidez o una confirmación pendiente pueden retrasar la salida. Si la posición supera el máximo vendible por orden, la liquida por tramos y conserva la señal entre reinicios.

La liquidez y el volumen son mediciones del proveedor, no una auditoría de reservas. El momento guardado es el de consulta. DEX Screener no proporciona aquí una marca de actualización individual garantizada. El chequeo del mint detecta cambios de programa o formato. USDC conserva riesgo de emisor, incluidas sus facultades de emisión y congelación.

## Conectar un analista externo

Copia `prompts/agent_instructions.md` en el campo de instrucción de sistema de tu cliente. Dale lectura del resultado de `scan` y permiso para escribir únicamente `state/analysis.json`. Evita darle terminal general, edición del repositorio, acceso al directorio personal o al MCP de firma. Estos permisos se configuran en el cliente que aloja el modelo. El proyecto puede ejecutarse sin LLM con su estrategia de referencia.

```sh
mkdir -p state
python3 -m src.execution_engine scan
# El cliente escribe state/analysis.json con el esquema descrito en el prompt.
python3 -m src.execution_engine once --analysis state/analysis.json
```

El informe caduca a los cinco minutos. El motor exige evidencia literal de ambos feeds y vuelve a aplicar las reglas. El analista debe mantener el informe actualizado si se usa `run --analysis state/analysis.json`.

## Qué conecta realmente Phantom

Verificado el 29 de noviembre de 2026 en el código de `@phantom/cli` 3.0.3 y en la referencia de Phantom. La CLI expone MCP con `--mcp`. El flujo actual emplea autorización de dispositivo mediante navegador y Google o Apple. El servidor MCP oficial independiente también existe. Este flujo no requiere un App ID de Phantom Portal. Tutoriales anteriores pueden usar nombres de herramientas o requisitos distintos.

Phantom aprovisiona una **cartera dedicada para el agente**. Crear otra cuenta en la extensión personal no selecciona esa cuenta para MCP. La referencia admite Solana y ciertas redes EVM, incluidas Ethereum y Base; indica restricciones por operación (por ejemplo, envíos en Arbitrum y BSC). Este proyecto solo ejecuta swaps spot en Solana mainnet. El RPC configurable se emplea para lecturas y conciliación. Phantom elige su ruta de swap y su infraestructura de envío.

### Cartera secundaria y prueba de sesión para un operador elegible

El simulador está disponible sin conectarse al servicio. La integración con Phantom requiere cumplir sus condiciones de edad y uso. La sesión es material de firma sensible y la cartera principal debe quedar fuera del entorno del agente.

1. Usa un usuario de sistema dedicado con directorio personal persistente. En esa cuenta instala Python 3.11+ y Node.js 22 LTS o superior con npm. En `crypto-trading-agent`, instala solo las dependencias de esta integración:

   ```sh
   python3 -m venv .venv
   . .venv/bin/activate
   python -m pip install -r requirements-phantom.txt
   npm install --prefix . --ignore-scripts
   ./node_modules/.bin/phantom login
   ./node_modules/.bin/phantom wallet addresses
   ```

2. **TODO: aprobación humana en el navegador.** Verifica el dominio y la solicitud de dispositivo. Completa el acceso directamente en Phantom. Usa la dirección Solana dedicada del índice 0. Guarda una copia independiente de esa dirección pública y del identificador de cartera. No importes la principal ni introduzcas una seed phrase en el bot, chat, código, .env o GitHub. Si custodias otra cartera con frase de recuperación, mantenla fuera de línea.
3. **TODO: fijar la identidad.** Copia la dirección dedicada en `PHANTOM_PUBLIC_KEY`. Ejecuta `python -m src.execution_engine enroll --live`, verifica la dirección y escríbela para inscribirla. Este comando solo lee identidad y saldos. Deja la cartera vacía para probar el reinicio. Cierra el proceso y ejecuta `python -m src.execution_engine wallet-check --live` desde el mismo usuario. Requiere coincidencia de dirección, wallet ID y organización. No adopta una identidad distinta al reiniciar.
4. Protege `~/.phantom-mcp/` con permisos 700 y `session.json` con 600. Phantom guarda en ese archivo credenciales de sesión y claves de autorización (*stamper*). Una sesión local existente puede ser rechazada por el servidor. Conserva el volumen y una copia cifrada bajo tu custodia del estado y, conforme a tu política de custodia, de las credenciales. No lo compartas entre agentes. Si hay un nuevo login, una dirección inesperada o dudas sobre la recuperación, detén el proceso y verifica la cartera original antes de usar fondos. Nunca borres la sesión para reparar un fallo de red a ciegas.

### Secuencia real, inicialmente manual

**TODO: validar con la instalación y la cuenta del operador.** Las pruebas del repositorio usan dobles de Phantom. Antes de habilitar envíos, revisa el pin, la recuperación y el resultado de `preview`. Para un ensayo autenticado, con fondos disponibles en la cartera dedicada y una vez revisados los resultados de paper, configura `DRY_RUN=false`, conserva `MANUAL_CONFIRMATION=true` y ejecuta `python -m src.execution_engine preview --live`. Respeta los filtros y puede devolver HOLD. Cuando haya una señal, prepara y simula la transacción y termina antes de firmar. Reserva inicial de red: 0,01 SOL según las reglas.

Una vez comprobado el preview, el comando operativo es `python -m src.execution_engine once --live`. Para supervisión continua se utiliza `run --live`. El motor solicita a `buy` una cotización de venta exacta en unidades atómicas con slippage automático desactivado. Rechaza cambios de activos inesperados, importes fuera de límites, avisos o simulación ausente. Muestra la dirección, los importes, las variaciones esperadas y el hash de los bytes; la confirmación en terminal se liga a ese hash. Antes del envío vuelve a comprobar el saldo, la identidad, el tamaño y la caducidad de la lectura y de la cotización. Solo envía los mismos bytes por `solana_send`. Los porcentajes de cartera se calculan sobre SOL disponible y USDC. Otros activos quedan fuera.

Los límites y la confirmación se aplican **en este motor**. Un proceso con acceso directo al MCP o a las credenciales podría operar por fuera. Mantén el analista y el firmante en cuentas de sistema separadas cuando automatices. Una revisión explícita de `MANUAL_CONFIRMATION` afecta a todas las operaciones reales, incluidas salidas.

### Reinicios, errores y resultados

- `history --live` exporta el diario real. `INTENT` se guarda antes de enviar. `SUBMITTED` contiene la firma devuelta. El siguiente ciclo consulta `getTransaction` con compromiso `finalized`, registra los movimientos efectivos y emite `FINALIZED`. Para una única orden, vuelve a ejecutar `once --live` para conciliar. El motor no reenvía una intención pendiente.
- Si el envío tuvo un resultado indeterminado, falta la firma, la cadena informa de fallo o los movimientos no cuadran, conserva el diario, coteja las operaciones de la dirección en un explorador y reconcilia con el operador. El motor no permite reanudar con una intención pendiente. No borres ni edites el diario a ciegas. El coste de compra usa USDC efectivamente debitado y SOL neto recibido. El resultado de venta excluye la comisión nativa de salida; el metadato de la transacción finalizada contiene esa comisión.
- `CTRL+C` detiene el proceso. Para una pausa por racha o por conexión, identifica la causa, verifica identidad y saldo y usa `python3 -m src.execution_engine resume` (añade `--live` para el diario real). Exige confirmación por terminal y registra el reinicio de los contadores.
- SQLite mantiene juntos el evento y su estado. Haz copias seguras del diario con el proceso detenido. Los ficheros .env, sesiones, dependencias, logs e historiales están excluidos de Git. Revisa cualquier archivo nuevo antes de publicarlo.

## Fuentes primarias

- [Phantom MCP: instalación, autenticación y sesión](https://docs.phantom.com/phantom-mcp-server/setup) · [Carteras dedicadas](https://docs.phantom.com/phantom-mcp-server/account-types) · [Herramientas y redes](https://docs.phantom.com/phantom-mcp-server/tools)
- [Implementación oficial de la CLI](https://github.com/phantom/phantom-connect-sdk/tree/main/packages/cli) · [Agent kit de referencia](https://github.com/phantom/phantom-agent-kit) · [Condiciones de Phantom](https://phantom.com/terms)
- [RPC y clústeres Solana](https://solana.com/docs/references/clusters) · [Mint nativo de WSOL](https://solana.com/docs/tokens/basics/sync-native) · [Direcciones USDC de Circle](https://developers.circle.com/stablecoins/usdc-contract-addresses)
- [API de DEX Screener](https://docs.dexscreener.com/api/reference) · [RSS de CoinDesk](https://www.coindesk.com/coindesk-news/2021/09/17/coindesk-rss) · [RSS de la Reserva Federal](https://www.federalreserve.gov/feeds/feeds.htm)
