import { ArrowLeft } from 'lucide-react';
import { Button } from '../../ui/Button/Button';
import { Icon } from '../../ui/Icon/Icon';
import styles from './AdminBackButton.module.css';

/** Единая кнопка возврата с админских экранов в управление группой. */
export function AdminBackButton({ onClick }: { onClick: () => void }) {
  return (
    <div className={styles.wrap}>
      <Button variant="secondary" icon={<Icon icon={ArrowLeft} />} onClick={onClick}>
        К управлению группой
      </Button>
    </div>
  );
}
