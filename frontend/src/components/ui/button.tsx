import type { ComponentProps } from 'react'
import { Slot } from '@radix-ui/react-slot'
import { cva } from 'class-variance-authority'
import type { VariantProps } from 'class-variance-authority'
import { cn } from '@/lib/utils'

// shadcn/ui Button source, with variants mapped to the workbench design tokens.
const buttonVariants = cva(
  'inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md font-medium disabled:pointer-events-none [&_svg]:pointer-events-none [&_svg]:shrink-0',
  { variants: { variant: { default: 'primary-button', outline: '', destructive: 'danger-button', ghost: 'compact-button' } },
    defaultVariants: { variant: 'default' } },
)

export function Button({ className, variant, asChild = false, ...props }: ComponentProps<'button'> & VariantProps<typeof buttonVariants> & { asChild?: boolean }) {
  const Comp = asChild ? Slot : 'button'
  return <Comp data-slot="button" className={cn(buttonVariants({ variant }), className)} {...props} />
}
