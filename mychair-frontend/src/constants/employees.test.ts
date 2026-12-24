import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

import {
  EMPLOYEE_ROLE_FILTER_OPTIONS,
  EMPLOYEE_ROLE_LABELS,
  SUPER_ADMIN_EMPLOYEE_ROLE_FILTER_OPTIONS,
} from './employees.ts';

const frontendRoot = resolve(import.meta.dirname, '../..');

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

test('EMPLOYEE_ROLE_LABELS maps salon_owner to exact "Salon Owner" and preserves existing roles', () => {
  assert.equal(EMPLOYEE_ROLE_LABELS.salon_owner, 'Salon Owner');
  assert.equal(EMPLOYEE_ROLE_LABELS.salon_manager, 'Manager');
  assert.equal(EMPLOYEE_ROLE_LABELS.employee, 'Staff');
});

test('EMPLOYEE_ROLE_FILTER_OPTIONS excludes salon_owner for non-super-admin roles', () => {
  assert.deepEqual(
    EMPLOYEE_ROLE_FILTER_OPTIONS.map((o) => o.value),
    ['', 'salon_manager', 'employee']
  );
  assert.equal(
    EMPLOYEE_ROLE_FILTER_OPTIONS.some((o) => o.value === 'salon_owner'),
    false
  );
});

test('SUPER_ADMIN_EMPLOYEE_ROLE_FILTER_OPTIONS includes salon_owner as "Salon Owner"', () => {
  const ownerOption = SUPER_ADMIN_EMPLOYEE_ROLE_FILTER_OPTIONS.find(
    (o) => o.value === 'salon_owner'
  );
  assert.deepEqual(ownerOption, { value: 'salon_owner', label: 'Salon Owner' });
  assert.deepEqual(
    SUPER_ADMIN_EMPLOYEE_ROLE_FILTER_OPTIONS.map((o) => o.value),
    ['', 'salon_owner', 'salon_manager', 'employee']
  );
});

test('Employees page and modals wire super-admin role filter and Salon Owner role display', () => {
  const employeesPage = readSrc('src/pages/SalonManagement/Employees/index.tsx');
  const viewModal = readSrc('src/components/employees/EmployeeViewModal.tsx');
  const editModal = readSrc('src/components/employees/EmployeeEditModal.tsx');

  assert.match(employeesPage, /SUPER_ADMIN_EMPLOYEE_ROLE_FILTER_OPTIONS/);
  assert.match(employeesPage, /EMPLOYEE_ROLE_FILTER_OPTIONS/);
  assert.match(employeesPage, /EMPLOYEE_ROLE_LABELS\[employee\.role\]/);
  assert.match(viewModal, /EMPLOYEE_ROLE_LABELS\[employee\.role\]/);
  assert.match(editModal, /value:\s*'salon_owner',\s*label:\s*'Salon Owner'/);
  assert.match(editModal, /disabled=\{employee\.role === 'salon_owner'\}/);
});
