# Cambios

Las versiones anteriores a la 0.6.0 están descritas en las [releases de GitHub](https://github.com/eclyptox/niba-ha/releases).

## 0.7.0 — 2026-12-03

### Nuevo

- **Inicio de sesión con email y contraseña.** Niba ha pasado a dar tokens que duran **16 horas** (antes, 90 días) y su web no puede renovarlos sin volver a entrar, así que con un token pegado la integración se quedaba sin acceso cada noche. Ahora puede conectar con el email y la contraseña de la cuenta: inicia sesión sola, renueva el token una hora antes de que caduque y vuelve a entrar si Niba lo rechaza antes de tiempo. Cada token nuevo se guarda en la configuración para no tener que iniciar sesión tras un reinicio.
- Añadir, volver a autenticar y **Reconfigurar** ofrecen las dos formas. Reconfigurar pasa una entrada existente de token a email y contraseña sin perder el historial.

### Arreglado

- La tarjeta decía «Token caducado» cuando al token le quedaba menos de un día. Ahora cuenta las horas, y con email y contraseña no muestra el aviso.
- El aviso de Reparaciones decía «caduca en 0 días» en ese mismo caso; ahora da las horas.

## 0.6.0 — 2026-12-03

### Arreglado

- **Energy Dashboard en Home Assistant 2026.11 o posterior.** Desde esa versión HA descarta las estadísticas importadas que no declaran `mean_type` y `unit_class`, y la integración no los mandaba: las lecturas horarias de Niba dejaban de llegar al panel de energía sin ningún error visible. Ahora se mandan cuando la versión de HA los admite (y se sigue mandando `has_mean` en las anteriores). El hueco se rellena solo en la primera importación tras actualizar.
- **Consumo acumulado tras un reinicio.** Si HA arrancaba entre el cierre de un período y la llegada de su factura, el primer valor tras el arranque salía por debajo del anterior y el Energy Dashboard lo tomaba como un contador reiniciado. El mínimo restaurado se aplica ahora antes de escribir ese primer estado.
- **Token caducado.** Se comprueba la fecha de caducidad del JWT antes de cada ciclo y se pide volver a autenticar sin hacer peticiones a Niba, como ya decía la documentación.

### Nuevo

- **Tarjeta `custom:niba-card`** incluida en la integración, sin instalar nada aparte: período en curso con anillo de progreso frente a la estimación de Niba, media diaria, monedero y batería solar, gráfica de los últimos días (kWh o €, con el vertido a red) con curva horaria al tocar un día, y facturas con desglose. Editor visual y colores que siguen el tema.
- **Aviso en Reparaciones** una semana antes de que caduque el token.
- **Reconfigurar** para cambiar el token cuando quieras, sin esperar a que caduque. Tanto aquí como al volver a autenticar se rechaza un token de otra cuenta de Niba.
- **Sensores**: «Consumo último día» (con fecha, importe y hora punta), «Vertido último día» (solo con autoconsumo) y «Facturado últimos 12 meses».
- **Botón «Actualizar ahora»**: pide todo a Niba en el momento, facturas incluidas.
- **Diagnósticos** descargables con las respuestas en bruto de Niba, sin token, CUPS ni datos personales.
- El dispositivo de cada suministro se muestra como servicio y enlaza a la web de clientes de Niba.

### Interno

- Las lecturas de los últimos 35 días se piden con las facturas y la importación de estadísticas las reutiliza en lugar de repetir la petición.
- 132 tests, verificados contra Home Assistant 2025.1 y 2026.2.
