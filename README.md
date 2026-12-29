# DJ Studio Extended

Aplicación de escritorio para DJ: analiza el BPM y los compases de una canción, separa sus pistas, crea una versión extended con intro instrumental y outro solo con la voz, y pone hot cues para rekordbox. Todo se procesa en tu ordenador. Hasta la versión 3.3 se llamaba Extended Studio.

**[Manual en PDF](Manual%20de%20DJ%20Studio%20Extended.pdf)**: instalación paso a paso, uso y solución de problemas.

## Instalar

Descarga `DJ Studio Extended.exe` de este repositorio y ábrelo. No hace falta instalar Python. La primera vez descarga los componentes y crea un icono en el escritorio. Necesita Windows de 64 bits y espacio libre: 14 GB con tarjeta NVIDIA, 7 GB sin ella.

Con la primera canción descarga el modelo de separación: 80 MB en calidad rápida, 1,2 GB en alta y 1,8 GB en máxima.

### Actualizaciones

Al abrirse, el programa compara su versión con la de `app/version.txt` en el repositorio público escrito en **Ajustes** (viene puesto este). Si hay una más nueva, la descarga y la instala. Sin conexión se abre igual, y si la versión nueva no arranca, vuelve a la anterior. Conserva las canciones guardadas, los modelos y los componentes.

Si vienes de Extended Studio, la primera vez que lo abras se actualiza y la segunda aparecen el nombre y el icono nuevos.

Para publicar una versión, sube los archivos cambiados, incluidos `app/version.txt` con un número mayor y el `.exe`, a la rama principal. `Extended Studio.exe` es el mismo programa que `DJ Studio Extended.exe`: hace falta para que se actualicen las instalaciones 3.3 y anteriores.

### Crear el .exe

`python escritorio/crear_exe.py <paquete Microsoft.Web.WebView2 descomprimido> "DJ Studio Extended.exe"`. Usa el compilador de C# que trae Windows.

## Crear una extended

1. **Abrir canción**: WAV, FLAC o AIFF para la mejor calidad. También MP3 y M4A.
2. **Comprobar el ritmo**: pulsa ▶ y «Metrónomo». Las líneas rojas (compases) deben caer en el primer golpe de cada compás; las grises son los demás tiempos. Si no cuadra, muévelas con las flechas de «Compás 1».
3. **Crear extended**: elige la calidad y pulsa el botón. La aplicación hace por dentro todo lo necesario.
4. **Descargar**: escúchala y descárgala en WAV, FLAC o MP3 a 320 kbps.

Después puedes cambiar los estilos y la duración de la intro y la outro, o arrastrar en la onda pequeña las marcas «Entra» y «Sale» y las zonas «Base» y «Voz». Pulsa «Actualizar extended» para aplicar los cambios.

### Transición entre partes

La base de la intro llega entera a la canción y sigue debajo hasta que esta trae la suya, para que no quede un hueco. Si el trozo elegido tiene un corte, se rellena con el mismo tiempo de otro compás. En la salida, la base del final continúa bajo la voz de la outro y se va apagando. La outro sale del estribillo si se puede, a un volumen igualado con el final de la canción, y sus pausas se cubren con un eco a tempo. Termina donde la voz acaba la frase, con una bajada suave. «Corte directo» une las partes sin mezclarlas.

## Varias canciones a la vez

Pulsa «Varias canciones», elige qué hacer (extended, pistas o las dos), la calidad y el formato, y añade o arrastra los archivos. Se procesan en cola y se guardan solas en `Música\DJ Studio Extended` (o en `Música\Extended Studio`, si ya la tenías con archivos). Las que tengan compases dudosos quedan señaladas y puedes corregirlas hasta que cierres el programa.

## Separar pistas

Es una función independiente: no hace falta crear la extended. Abre una canción, elige la calidad en «Separar pistas» y pulsa el botón. Después puedes escuchar y descargar cada pista (voz, instrumental, batería, bajo y melodía), o todas en un ZIP, en WAV, FLAC o MP3 a 320 kbps.

Las dos funciones comparten el trabajo: si ya has hecho una, la otra no vuelve a separar la canción.

## Hot cues para rekordbox

Pulsa «Hot cues», abre la colección exportada de rekordbox (Archivo, Biblioteca, Exportar colección en formato xml), elige canciones y pulsa «Buscar hot cues». Pone hasta 8 puntos por canción, uno por pad: A Inicio, B Ritmo, C Voz, D Estribillo, E Base, F Corte, G Estribillo final y H Salida. Después crea `Música\DJ Studio Extended\Hot cues para rekordbox.xml`, que se importa desde el apartado «rekordbox xml» con «Importar a la colección».

Las canciones no se modifican. De cada exportación se guarda una copia en `Música\DJ Studio Extended\Copias de rekordbox`, y «Volver a estos» prepara el archivo para recuperar los hot cues de esa fecha. Antes de la primera vez haz también una copia completa en rekordbox (Archivo, Biblioteca, Copia de seguridad de la biblioteca). Los pasos detallados y los problemas habituales están en el [manual](Manual%20de%20DJ%20Studio%20Extended.pdf).

## Mis canciones y espacio

Las canciones que abres son temporales: al cerrar el programa se borran, salvo las que marques con «Guardar». De las guardadas se conservan el archivo original y tres pistas; lo demás se recalcula al abrirlas.

- Si la abriste en MP3 o M4A, las pistas se guardan en MP3 a 320 kbps: unos 30 o 40 MB por canción. Las guardadas con versiones anteriores se convierten solas.
- Si la abriste en WAV, FLAC o AIFF, se guardan sin pérdida: unos 100 MB o más.

En «Mis canciones» ves lo que ocupa cada una, abres su carpeta con «Ver archivos» y las eliminas de una en una o varias a la vez. Tus archivos originales y lo descargado no se tocan.

## La onda

- Rojo: bombo y bajo. Verde: voz y medios. Azul: platos y agudos.
- Arrastra la onda grande para moverte y usa la rueda para el zoom. La pequeña muestra la canción entera.
- Si la canción cambia de beat, cada sección tiene su BPM: sitúa el cursor en ella para corregirla. Si hay un compás cortado, sitúa el cursor donde empieza el siguiente y pulsa «Compás en el cursor».
- El BPM se muestra entre 79 y 161: un trap a 70 aparece como 140. Cámbialo con «÷2» si lo prefieres.

## Calidad

- Rápida: un modelo ligero, unas 4 veces más rápido. Puede dejar restos de voz en la instrumental.
- Alta y máxima: modelos RoFormer. Sin una tarjeta NVIDIA pueden tardar media hora o más por canción.
- La parte original de la extended se copia muestra a muestra, a su frecuencia original. En los compases de transición se le suma la base o la voz; con «Corte directo» no se le suma nada.
- Voz + batería + bajo + melodía suman la canción original.
- Un MP3 no gana calidad al exportarlo a WAV. Parte de un WAV o FLAC siempre que puedas.

## Carpetas

- `data`: canciones abiertas y guardadas. No se suben a GitHub.
- `models`: modelos de separación.
- `escritorio`: código del `.exe`.
