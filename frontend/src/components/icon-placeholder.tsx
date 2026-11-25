/* Extend UI 的图标占位组件：它的组件里只写图标名，不直接绑某个图标库。
   我们项目统一用 lucide，所以这里把 lucide 名字映射成真实图标，其余图标库的参数忽略。 */

import type { ComponentProps, ComponentType } from "react";
import * as lucideIcons from "lucide-react";

type IconProps = ComponentProps<"svg"> & {
  lucide?: string;
  tabler?: string;
  hugeicons?: string;
  phosphor?: string;
  remixicon?: string;
};

const icons = lucideIcons as unknown as Record<
  string,
  ComponentType<ComponentProps<"svg">> | undefined
>;

export function IconPlaceholder({ lucide, ...props }: IconProps) {
  const Icon = lucide ? icons[lucide] : undefined;
  // 找不到对应图标时退化成空 svg，避免整块组件崩掉
  if (!Icon) return <svg {...props} />;
  return <Icon {...props} />;
}
