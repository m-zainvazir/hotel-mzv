-- Harbor View Suites demo data — runs in its OWN Supabase project, never the
-- platform's. The bot reaches this through Supabase's hosted MCP server
-- (execute_sql), which is raw SQL: pointing it at the platform database would
-- hand the model every tenant's rows and the Vault. See README.md.
--
-- The bot is instructed to call only the three functions below, never to touch
-- the tables directly. Each function re-checks what it needs itself, so a work
-- order can't be created for a room/name pair that doesn't match even if the
-- model skips lookup_room.
--
-- Idempotent: safe to re-run; it resets the demo data.

drop table if exists public.work_orders;
drop table if exists public.guests;

create table public.guests (
  room        text primary key,
  first_name  text not null,
  last_name   text not null,
  phone       text not null,
  check_in    date not null,
  check_out   date not null
);

create table public.work_orders (
  id                text primary key,
  room              text not null references public.guests(room),
  guest_last_name   text not null,
  category          text not null,
  issue             text not null,
  priority          text not null default 'normal' check (priority in ('normal', 'high')),
  status            text not null default 'open' check (status in ('open', 'scheduled', 'done', 'cancelled')),
  scheduled_for     text,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);

create sequence if not exists public.work_order_seq start 1001;
select setval('public.work_order_seq', 1001, false);

insert into public.guests (room, first_name, last_name, phone, check_in, check_out) values
  ('101', 'Amelia',  'Hart',     '+923001110101', current_date - 1, current_date + 2),
  ('108', 'Omar',    'Siddiqui', '+923001110108', current_date - 2, current_date + 1),
  ('204', 'Daniel',  'Brooks',   '+923001110204', current_date - 1, current_date + 3),
  ('207', 'Sara',    'Malik',    '+923001110207', current_date,     current_date + 4),
  ('215', 'Liam',    'Chen',     '+923001110215', current_date - 3, current_date + 1),
  ('302', 'Fatima',  'Raza',     '+923001110302', current_date - 1, current_date + 5),
  ('310', 'Noah',    'Fischer',  '+923001110310', current_date,     current_date + 2),
  ('412', 'Hannah',  'Okafor',   '+923001110412', current_date - 2, current_date + 2),
  ('505', 'Yusuf',   'Karim',    '+923001110505', current_date - 1, current_date + 6),
  ('601', 'Grace',   'Walsh',    '+923001110601', current_date,     current_date + 3);

-- Verify a caller: room AND surname must both match. On a mismatch it says only
-- "not verified" — never whose room it is, so a wrong guess leaks nothing.
create or replace function public.lookup_room(p_room text, p_last_name text)
returns json language sql stable as $$
  -- A small model sometimes calls this before the guest has given a surname,
  -- passing a placeholder. Treat those as missing, so the reply tells it to ASK
  -- rather than telling the guest their details don't match.
  select case when coalesce(trim(p_last_name), '') = '' or coalesce(trim(p_room), '') = ''
      or lower(trim(p_last_name)) in ('unknown', 'null', 'none', 'n/a', 'na', '?', 'guest', 'tbd', 'last name', 'lastname', '<last name>') then
    json_build_object('verified', false, 'missing', true,
      'message', 'Not checked: you need BOTH the room number and the last name. Ask the guest for whichever is missing.')
  else coalesce(
    (select json_build_object(
        'verified', true, 'room', g.room, 'first_name', g.first_name,
        'last_name', g.last_name, 'phone', g.phone, 'check_out', g.check_out)
       from public.guests g
      where g.room = trim(p_room)
        and lower(g.last_name) = lower(trim(p_last_name))),
    json_build_object('verified', false, 'room', trim(p_room),
      'message', 'NOT VERIFIED: the last name ' || trim(p_last_name) || ' does not match room '
        || trim(p_room) || '. Tell the guest plainly that this name does not match the room, '
        || 'do NOT address them by that name, and ask them to repeat the room number and last name.')) end;
$$;

create or replace function public.create_work_order(
  p_room text, p_last_name text, p_category text, p_issue text, p_priority text default 'normal')
returns json language plpgsql as $$
declare
  v_id text;
begin
  if not exists (select 1 from public.guests
                  where room = trim(p_room) and lower(last_name) = lower(trim(p_last_name))) then
    return json_build_object('created', false,
      'message', 'Not verified: room number and last name do not match. Do not create a work order.');
  end if;
  v_id := 'WO-' || nextval('public.work_order_seq');
  insert into public.work_orders (id, room, guest_last_name, category, issue, priority)
  values (v_id, trim(p_room), trim(p_last_name), lower(trim(p_category)), p_issue,
          case when lower(p_priority) = 'high' then 'high' else 'normal' end);
  return json_build_object('created', true, 'work_order_id', v_id, 'room', trim(p_room), 'status', 'open');
end;
$$;

-- Called only AFTER the calendar has confirmed a booking.
create or replace function public.schedule_work_order(p_work_order_id text, p_scheduled_for text)
returns json language plpgsql as $$
begin
  update public.work_orders
     set status = 'scheduled', scheduled_for = p_scheduled_for, updated_at = now()
   where id = upper(trim(p_work_order_id));
  if not found then
    return json_build_object('updated', false, 'message', 'No such work order.');
  end if;
  return json_build_object('updated', true, 'work_order_id', upper(trim(p_work_order_id)),
                           'status', 'scheduled', 'scheduled_for', p_scheduled_for);
end;
$$;

-- The live work-orders page (work-orders.html) reads with this project's
-- publishable/anon key. Only work_orders is readable that way, and only read;
-- guests stay private. Fictional data in a demo-only project.
alter table public.guests enable row level security;
alter table public.work_orders enable row level security;
drop policy if exists "anon reads work orders" on public.work_orders;
create policy "anon reads work orders" on public.work_orders for select to anon using (true);
revoke all on public.guests from anon, authenticated;
revoke insert, update, delete on public.work_orders from anon, authenticated;
grant select on public.work_orders to anon;
revoke execute on function public.lookup_room(text, text) from anon, authenticated, public;
revoke execute on function public.create_work_order(text, text, text, text, text) from anon, authenticated, public;
revoke execute on function public.schedule_work_order(text, text) from anon, authenticated, public;
