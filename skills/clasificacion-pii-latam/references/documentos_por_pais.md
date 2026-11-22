# Documentos y datos personales por país

Todos los ejemplos son sintéticos. Los patrones sirven para interpretar `patrones` y `ejemplos_enmascarados` de `muestrear_columna`.

| País | Dato | Formato | Ejemplo sintético | pii |
| --- | --- | --- | --- | --- |
| CO | Cédula de ciudadanía (CC) | 6 a 10 dígitos, sin separadores (a veces con puntos de miles) | `1020304050`, `52.123.456` | directa |
| CO | NIT (empresa) | 9 dígitos + dígito de verificación | `900123456-7` | no (persona jurídica) |
| PE | DNI | 8 dígitos | `45678912` | directa |
| PE | RUC | 11 dígitos; empieza con 10 (persona natural), 15, 17 o 20 (empresa) | `20123456789` | indirecta si es persona natural (10...), no si es empresa |
| PA | Cédula | `P-TTTT-AAAAAA`: provincia (1-13 o PE/E/N/AV/PI), tomo, asiento | `8-123-456`, `PE-12-345`, `4-AV-123` | directa |
| PA | RUC | tomo/asiento de la cédula + DV, o folio de sociedad | `8-123-456 DV 12` | indirecta (persona natural) |
| MX | CURP | 18 caracteres: 4 letras, 6 dígitos de fecha, H/M, 2 letras de estado, 3 consonantes, homoclave, dígito | `GOMC800101HDFRRL09` | directa |
| MX | RFC | 12 (moral) o 13 (física): 3-4 letras, 6 dígitos de fecha, 3 de homoclave | `GOMC800101AB1` | directa (física), indirecta (moral) |
| MX | CLABE | 18 dígitos | `002010077777777771` | fin restringido |
| ES | DNI / NIF | 8 dígitos + letra de control (mod 23) | `12345678Z` | directa |
| ES | NIE | X/Y/Z + 7 dígitos + letra de control | `X1234567L` | directa |
| ES | IBAN | `ES` + 22 dígitos | `ES9121000418450200051332` | fin restringido |

## Datos comunes a todos los países

- **Correo electrónico**: `usuario@dominio`. Personal o corporativo identificable: `directa`.
- **Teléfono celular**: con prefijo `+57`, `+51`, `+507`, `+52`, `+34`; sin prefijo, 7 a 10 dígitos. Móvil de una persona: `directa`. Línea fija de una tienda o comercio: no es PII (ver `falsos_positivos.md`).
- **PAN (número de tarjeta)**: 13 a 19 dígitos que pasan el algoritmo de Luhn. `fin_sensible=restringido`. Un número de 16 dígitos que NO pasa Luhn probablemente no es un PAN (identificador interno).
- **Nombre completo, dirección completa, fecha de nacimiento + ciudad**: `directa` o `indirecta` según se combinen.
- **Cuenta de liquidación de comercios** (adquirencia): número de cuenta, CLABE, IBAN del comercio: `fin_sensible=restringido`, aunque el comercio sea persona jurídica.

## Cómo se ve en `muestrear_columna`

El servidor devuelve nombres de patrón como `cedula_pa`, `cedula_co`, `dni_pe`, `curp`, `rfc`, `nif`, `nie`, `email`, `telefono_celular`,
`pan`, `cuenta_bancaria`, `cod_postal`, `texto`. Un patrón con conteo menor al 80 % de `n` es "mayoritario con ruido": baja la confianza.
