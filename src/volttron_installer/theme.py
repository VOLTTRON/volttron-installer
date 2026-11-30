from nicegui import ui

def bento_card(padding: str = 'p-6', extra_classes: str = ''):
    """A consistent, reusable bento-style card panel with rounded-xl corners,
    flat elevation, and elegant borders that adapt to both light and dark themes.
    """
    # Combines default bento styles (rounded, flat, subtle border, matching light/dark colors)
    # with any extra classes passed in.
    base_classes = (
        f'bg-neutral-50 dark:bg-zinc-900 '
        f'rounded-2xl border border-neutral-200 dark:border-zinc-800 '
        f'shadow-none {padding} {extra_classes}'
    )
    return ui.card().classes(base_classes).props('flat')

def bento_list_item(on_click=None, padding: str = 'py-3 px-4', extra_classes: str = ''):
    """A consistent, reusable bento-style list item capsule with rounded corners,
    subtle border, light/dark responsive background, and click hover transitions.
    """
    base_classes = (
        f'bg-neutral-50 dark:bg-zinc-900 '
        f'rounded-xl border border-neutral-200 dark:border-zinc-800 '
        f'hover:bg-neutral-100 dark:hover:bg-zinc-800 transition-colors '
        f'mb-2 {padding} {extra_classes}'
    )
    return ui.item(on_click=on_click).classes(base_classes).props('clickable v-ripple')
