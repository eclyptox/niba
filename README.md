# Niba para Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?logo=homeassistantcommunitystore&logoColor=white)](https://github.com/hacs/integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.11%2B-blue?logo=homeassistant&logoColor=white)](https://www.home-assistant.io/)
[![Tests](https://img.shields.io/badge/tests-149%20passed-brightgreen?logo=pytest&logoColor=white)](tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Integración personalizada para Home Assistant que consulta el consumo eléctrico, facturas y saldo de los clientes de [Niba](https://niba.es), la cooperativa de energía renovable.

> **Requiere Home Assistant 2024.11 o posterior.**

## Entidades

| Sensor | Descripción |
| --- | --- |
| Consumo período actual | kWh del período en curso, con la fecha de inicio, la última lectura y los días transcurridos como atributos |
| Importe período actual | Importe acumulado del período en curso |
| Importe estimado fin de período | Estimación de Niba del importe al cierre del período |
| Consumo estimado fin de período | Estimación de Niba de los kWh al cierre del período |
| Consumo medio diario | kWh por día del período en curso |
| Importe medio diario | Coste por día del período en curso |
| Comparación período anterior | Variación porcentual frente al período anterior |
| Saldo monedero | Saldo disponible, con lo pendiente, cargado y gastado como atributos |
| Batería solar | Parte del saldo que proviene de los excedentes de autoconsumo |
| Última factura | Importe de la última factura, con el desglose completo como atributos: período, estado, consumo, base imponible, impuestos, término de potencia y de energía, alquiler del contador y excedentes de autoconsumo |
| Consumo último día | kWh del último día que Niba ha publicado, con la fecha, el importe y la hora punta como atributos |
| Vertido último día | kWh vertidos a la red ese día *(solo si tienes autoconsumo)* |
| Facturado últimos 12 meses | Suma de las facturas de los últimos 365 días, con el número de facturas como atributo |
| Consumo acumulado | Total histórico en kWh, apto para el Energy Dashboard |
| Caducidad del token | *(diagnóstico)* Fecha de expiración del JWT, para avisarte por automatización antes de que caduque |
| Actualizar ahora | *(botón)* Pide a Niba todo en el momento, facturas incluidas, sin esperar al ciclo de 6 horas |

## Tarjeta

<p align="center"><img src="docs/card.png" alt="Tarjeta de Niba con el período en curso, la gráfica de 30 días, la curva horaria de un día y el desglose de la última factura" width="420"></p>

<p align="center"><sub>Captura con datos de ejemplo.</sub></p>

La integración trae su propia tarjeta para el panel, **sin instalar nada más**: se registra sola al cargar la integración. En el editor del panel busca **Niba** en el selector de tarjetas, o añádela en YAML:

```yaml
type: custom:niba-card
```

Muestra:

- **Período en curso**: importe acumulado, kWh, variación frente al período anterior y un anillo con el porcentaje de la estimación de Niba que ya llevas gastado.
- **Media diaria, monedero y batería solar**, que abren el detalle de su sensor al tocarlas.
- **Los últimos 30 días** en barras (kWh o €), con la media y el vertido a red debajo si tienes autoconsumo. Al tocar un día se abre su **curva horaria** con la hora punta.
- **Facturas**: las últimas 12 en barras y el desglose de la seleccionada (energía, potencia, alquiler del contador, impuestos y descuento por autoconsumo), con el €/kWh y la comparación con tu media.
- Un aviso cuando al token pegado le queda poco (no sale con email y contraseña, que se renueva solo) y un botón para actualizar.

Opciones (todas se pueden cambiar desde el editor visual):

| Opción | Por defecto | Descripción |
| --- | --- | --- |
| `entry_id` | la primera | Punto de suministro, si tienes varios |
| `title` | `Niba` | Título de la cabecera |
| `days` | `30` | Días de la gráfica diaria (7-35) |
| `show_period` / `show_tiles` / `show_daily` / `show_bills` | `true` | Mostrar u ocultar cada bloque |

Los colores siguen el tema activo y se pueden ajustar con las variables `--niba-energy-color`, `--niba-money-color` y `--niba-solar-color` (por ejemplo desde el tema o con card-mod). La tarjeta no lee entidades: recibe los datos del coordinador por websocket (`niba/subscribe`) en cada actualización.

### Energy Dashboard

La integración importa las **lecturas horarias** que publica Niba (consumo de red y vertido a red) como estadísticas de largo plazo, con todo el histórico disponible desde el inicio de tu contrato. No son sensores: son estadísticas que puedes añadir directamente al panel de energía.

Para configurarlo, ve a **Ajustes → Paneles de control → Energía**:

- En **Red eléctrica → Consumo de la red**, añade `Niba <tu CUPS> consumo de red`.
- Si tienes autoconsumo, en **Devolución a la red** añade `Niba <tu CUPS> vertido a red`.

Los datos se refrescan cada 6 horas y Niba los publica con uno o dos días de retraso, así que el panel mostrará el histórico completo pero no el consumo del día en curso.

Cuando Niba emite una factura nueva, la integración crea una notificación persistente y dispara el evento `niba_new_bill` (con `billing_code`, `period`, `total_amount` y `status`), que puedes usar como disparador de automatizaciones.

Si tienes varios puntos de suministro en la misma cuenta, añade la integración una vez por cada CUPS.

## Instalación con HACS (recomendado)

1. En Home Assistant ve a **HACS → Integraciones → ⋮ → Repositorios personalizados**.
2. Añade `https://github.com/eclyptox/niba-ha` con categoría **Integración**.
3. Busca **Niba** en HACS e instala.
4. Reinicia Home Assistant.

## Instalación manual

1. Copia `custom_components/niba` dentro de la carpeta `custom_components` de tu configuración de Home Assistant.
2. Reinicia Home Assistant.

## Autenticación

Niba no expone una API pública. Al añadir la integración eliges cómo conectar:

### Email y contraseña (recomendado)

Home Assistant inicia sesión en Niba como lo hace su web (`POST /users/login`) y **renueva el acceso solo**, una hora antes de que caduque o si Niba lo rechaza antes de tiempo. No tienes que volver a hacer nada.

**Si entras en Niba con Google**, tu cuenta no tiene contraseña. Créala en la pantalla de inicio de sesión de [clientes.niba.es](https://clientes.niba.es) con **«¿Has olvidado tu contraseña?»** y tu email; después podrás seguir entrando con Google en la web.

El email y la contraseña se guardan en la configuración de Home Assistant (`.storage/core.config_entries`), como en cualquier otra integración con usuario y contraseña. Los diagnósticos los ocultan.

### Pegar un token

1. Entra en [clientes.niba.es](https://clientes.niba.es) e inicia sesión.
2. Pulsa **F12** para abrir las herramientas de desarrollo del navegador.
3. Ve a **Application → Local Storage → `https://clientes.niba.es`** (en Firefox la pestaña se llama **Almacenamiento**).
4. Copia el valor de la clave **`token`**: un texto largo que empieza por `eyJ`.

Puedes pegarlo tal cual (`token eyJ...`) o solo la parte JWT (`eyJ...`). El token se decodifica localmente solo para leer la fecha de expiración y el email; Niba lo valida al llamar a `/users/me`.

> **Los tokens de Niba duran ahora 16 horas** (hasta finales de 2026 duraban 90 días), y la web no tiene forma de renovarlos sin volver a iniciar sesión. Con un token pegado la integración deja de funcionar al día siguiente: úsalo solo para probar.

### Cambiar de modo o renovar

- *Ajustes → Dispositivos y servicios → Niba → ⋮ → Reconfigurar* permite pasar de token a email y contraseña (o al revés) sin perder el historial.
- Si Niba deja de aceptar el acceso, Home Assistant muestra **«Se requiere volver a autenticar»** con las dos opciones.
- Con un token pegado, aparece un aviso en *Ajustes → Reparaciones* antes de que caduque.
- En todos los casos se comprueba que la cuenta sea la misma con la que añadiste el suministro.

## Endpoints utilizados

| Endpoint | Descripción |
| --- | --- |
| `POST /users/login` | Inicio de sesión con email y contraseña |
| `GET /users/me` | Datos del titular de la cuenta |
| `GET /cups/{cups}/bills` | Historial de facturas |
| `GET /cups/{cups}/consumption-period` | Consumo del período de facturación actual |
| `GET /balances` | Saldo del monedero y batería solar |
| `GET /contracts` | Contratos, de donde se toma el CUPS |
| `GET /cups/{cups}/consumption-daily` | Lecturas horarias por día (Energy Dashboard, sensores del último día y tarjeta) |

## Notas técnicas

- Usa `aiohttp` a través del `DataUpdateCoordinator` de Home Assistant.
- Las cuatro peticiones de cada ciclo se lanzan en paralelo con `asyncio.gather`.
- Con un token pegado, su expiración se comprueba localmente antes de cada ciclo; si ha expirado, se pide volver a autenticar sin llamar a Niba. Con email y contraseña, la integración inicia sesión de nuevo por su cuenta.
- Intervalo de actualización: consumo cada 60 minutos; facturas y lecturas diarias cada 6 horas.
- **Diagnósticos**: *Ajustes → Dispositivos y servicios → Niba → ⋮ → Descargar diagnósticos* da las respuestas en bruto de Niba sin token, CUPS, nombre ni email, útil para abrir una incidencia si la API cambia.
- El CUPS se toma de `/contracts`, que es lo que hace la propia web de Niba, y se normaliza a sus primeros 20 caracteres: es la forma en que la API los identifica (sus respuestas devuelven `cups_electricity` con esa longitud). Si Niba deja de reconocer el CUPS guardado, la integración vuelve a consultar el contrato y se corrige sola.
- `end_at` del período es la última fecha con datos, no la fecha de cierre de la factura, así que no se expone ningún "días restantes".
- Las medias diarias usan los valores que envía Niba; si no llegan, se calculan dividiendo el consumo del período entre los días transcurridos (el mismo criterio que la web).
- El sensor de consumo acumulado nunca decrece. El total en bruto baja durante los días que van desde que Niba cierra un período hasta que emite la factura correspondiente, y Home Assistant leería esa bajada como un reinicio de contador en el Energy Dashboard.

### Sobre el saldo y la batería solar

Es normal que **Batería solar** y **Saldo monedero** coincidan: Niba manda los dos campos por separado (`amount` y `solar_battery`) y `solar_battery` es la parte del saldo que proviene de los excedentes de autoconsumo. Si todo tu saldo se ha generado así y no has gastado nada, los dos valores son iguales.

Para ver los importes en bruto, activa el log de depuración y busca `Raw /balances payload`:

```yaml
logger:
  default: warning
  logs:
    custom_components.niba: debug
```

## Desarrollo

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/ruff check custom_components tests
```

La tarjeta es un único fichero sin dependencias ni compilación: `custom_components/niba/frontend/niba-card.js`.
