library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity vhdl_mac_core is
    port (
        clk       : in  std_logic;
        rst_n     : in  std_logic;
        en        : in  std_logic;
        a_in      : in  std_logic_vector(7 downto 0);
        b_in      : in  std_logic_vector(7 downto 0);
        mac_out   : out std_logic_vector(15 downto 0);
        valid_out : out std_logic
    );
end entity vhdl_mac_core;

architecture rtl of vhdl_mac_core is
    signal acc_reg   : unsigned(15 downto 0) := (others => '0');
    signal valid_reg : std_logic := '0';
begin
    process (clk)
        variable prod_v : unsigned(15 downto 0);
    begin
        if rising_edge(clk) then
            if rst_n = '0' then
                acc_reg   <= (others => '0');
                valid_reg <= '0';
            elsif en = '1' then
                prod_v    := unsigned(a_in) * unsigned(b_in);
                acc_reg   <= acc_reg + prod_v;
                valid_reg <= '1';
            else
                valid_reg <= '0';
            end if;
        end if;
    end process;

    mac_out   <= std_logic_vector(acc_reg);
    valid_out <= valid_reg;
end architecture rtl;
