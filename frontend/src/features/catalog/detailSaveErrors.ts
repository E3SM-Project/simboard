import axios from 'axios';

import type { ValidationDetail } from '@/features/catalog/resourceEditing';

export interface DetailSaveError {
  message: string;
  validationDetails: ValidationDetail[];
}

export const getDetailSaveError = (
  error: unknown,
  entity: 'case' | 'execution',
): DetailSaveError => {
  if (axios.isAxiosError<{ detail?: unknown }>(error)) {
    const detail = error.response?.data?.detail;

    if (typeof detail === 'string') {
      return { message: detail, validationDetails: [] };
    }

    if (Array.isArray(detail)) {
      const validationDetails: ValidationDetail[] = [];
      for (const item of detail) {
        if (typeof item?.msg !== 'string' || !item.msg) continue;

        const loc = Array.isArray(item.loc)
          ? item.loc.filter(
              (part: unknown): part is string | number =>
                typeof part === 'string' || typeof part === 'number',
            )
          : [];
        validationDetails.push({ loc, msg: item.msg });
      }

      if (validationDetails.length > 0) {
        return {
          message: `One or more fields need attention before this ${entity} can be saved.`,
          validationDetails,
        };
      }
    }
  }

  return {
    message: error instanceof Error ? error.message : `Failed to update ${entity}.`,
    validationDetails: [],
  };
};
