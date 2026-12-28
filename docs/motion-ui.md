# Motion UI — Spotifree

> Adaptado de las instrucciones de Motion UI basadas en el reel de `@dansteltstudios`: **crossfade**, **shared element**, **magnification** y **blur**. La idea clave: no hace falta improvisar animaciones, hace falta nombrar el movimiento y usar la herramienta más simple que lo resuelva.

## Regla general

- El movimiento es mejora progresiva: si el motor no lo soporta, el usuario tiene `prefers-reduced-motion: reduce` o desactiva el botón **Motion** en la cabecera, la interfaz funciona igual sin animación.
- Animar solo `transform` y `opacity` (`filter: blur` con moderación). Nada de animar `width`, `height`, `top` o `left`: provocan reflow y se nota barato.
- Duraciones: micro-interacciones `150–250 ms`, transiciones de vista `240–420 ms`. Nunca más de `500 ms`.
- Easing por defecto: `cubic-bezier(0.22, 1, 0.36, 1)` (ease-out-quint).
- Respetar siempre `prefers-reduced-motion: reduce` y `html[data-motion="reduced"]`.

## Los 4 movimientos en Spotifree

1. **Crossfade (`220–260 ms`)**: al cambiar entre **En directo**, **Biblioteca** y **Ajustes**, y al filtrar la Biblioteca (`Todas` / `Completas` / `Incompletas`), usando `document.startViewTransition(...)`.
2. **Shared element (`360–400 ms`)**: al abrir una canción desde la sesión o la biblioteca, su carátula (`view-transition-name: track-cover`) y título (`view-transition-name: track-title`) viajan hasta el panel de detalle/reproductor. Solo 2 elementos compartidos por transición.
3. **Magnification**: dock flotante inferior con escala suave por curva gaussiana según distancia al cursor (`transform: translateY() scale()`), solo con puntero fino (`@media (hover: hover) and (pointer: fine)`).
4. **Blur**: `backdrop-filter: blur(14px)` en barra superior, dock y panel de detalle; desenfoque suave del contenido principal (`filter: blur(6px) brightness(0.72)`) cuando el detalle está abierto para guiar el ojo hacia un único foco.

## Checklist antes de dar por buena una animación

- [ ] ¿Funciona sin animación (`prefers-reduced-motion` y botón Motion Off)?
- [ ] ¿Solo anima `transform`, `opacity` o `filter`?
- [ ] ¿Dura menos de `500 ms` y no bloquea la interacción?
- [ ] ¿Se puede interrumpir o repetir sin saltos raros?
- [ ] ¿No provoca layout shift ni tapa controles?
- [ ] ¿Aporta orientación espacial o es solo decoración?
